"""Desktop control plane: online tool authorization, catalog and audit.

The desktop client runs the Agent loop locally (ADK-Rust 3.0). This router is
the *only* authority for what a signed-in user may do: every local or cloud
tool call reaches ``/desktop/authorize`` with the user's JWT before execution.
Revoking a permission in the matrix takes effect on the very next tool call.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db
from app.db.models import MCPServerModel, SkillModel, UserInstalledExtensionModel, UserModel
from app.services import audit_service
from app.services.permission_checker import has_permission

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/desktop", tags=["desktop-control"])

# Tools that need an explicit human confirmation even when the role allows them.
CONFIRM_TOOLS: frozenset[str] = frozenset({
    "write_file",
    "edit_file",
    "run_command",
    "desktop_cloud_call",
})


class AuthorizeRequest(BaseModel):
    tool: str = Field(..., min_length=1, max_length=200)
    args: dict[str, Any] = Field(default_factory=dict)
    origin: str = Field(default="local", max_length=64)


class AuthorizeResponse(BaseModel):
    decision: str  # allow | deny | approval
    permission: str
    reason: str = ""


class AuditEvent(BaseModel):
    action: str = Field(..., min_length=1, max_length=120)
    tool: str = Field(default="", max_length=200)
    result: str = Field(default="allow", max_length=32)
    detail: dict[str, Any] = Field(default_factory=dict)


def _audit(
    db: Session,
    request: Request | None,
    *,
    action: str,
    actor: UserModel,
    result: str = "allow",
    tool: str = "",
    detail: dict[str, Any] | None = None,
) -> None:
    ctx = audit_service.request_context(request)
    payload = dict(detail or {})
    if tool:
        payload["tool"] = tool
    try:
        audit_service.record(
            db,
            action=action,
            actor=actor,
            result=result,
            ip=ctx["ip"],
            user_agent=ctx["user_agent"],
            detail=payload,
        )
    except Exception:  # noqa: BLE001 -- 审计失败不得阻断工具授权
        logger.warning("desktop audit failed", exc_info=True)


def _permission_for_tool(tool: str, origin: str) -> str:
    """Resolve one tool call to a single permission point."""
    if origin.startswith("mcp:") or tool.startswith("mcp__") or tool.startswith("mcp:"):
        return "desktop:mcp_install"
    if tool in ("read_file", "list_dir", "grep_files"):
        return "desktop:local_read"
    if tool in ("write_file", "edit_file", "apply_patch"):
        return "desktop:local_write"
    if tool in ("run_command", "shell"):
        return "desktop:local_shell"
    if tool in ("desktop_cloud_call", "cloud_tool", "cloud_catalog", "cloud_permissions"):
        return "desktop:cloud_tool"
    if tool.startswith("danger_"):
        return "desktop:dangerous"
    return "desktop:local_read"


def _check_permission(db: Session, user: UserModel, permission: str) -> bool:
    """Single runtime gate; literal calls keep the CI consumer gate honest."""
    if permission == "desktop:local_read":
        return has_permission(db, user, "desktop:local_read")
    if permission == "desktop:local_write":
        return has_permission(db, user, "desktop:local_write")
    if permission == "desktop:local_shell":
        return has_permission(db, user, "desktop:local_shell")
    if permission == "desktop:cloud_tool":
        return has_permission(db, user, "desktop:cloud_tool")
    if permission == "desktop:mcp_install":
        return has_permission(db, user, "desktop:mcp_install")
    if permission == "desktop:dangerous":
        return has_permission(db, user, "desktop:dangerous")
    return False


@router.post("/authorize", response_model=AuthorizeResponse)
def authorize_tool(
    body: AuthorizeRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
) -> AuthorizeResponse:
    """Online gate invoked before every local or cloud tool execution."""
    perm = _permission_for_tool(body.tool, body.origin)
    if not _check_permission(db, current_user, perm):
        _audit(
            db, request, action="desktop.tool.authorize", actor=current_user,
            result="deny", tool=body.tool, detail={"permission": perm, "decision": "deny"},
        )
        return AuthorizeResponse(
            decision="deny", permission=perm,
            reason=f"当前角色缺少权限点 {perm}，无法调用工具 {body.tool}",
        )

    decision = "approval" if body.tool in CONFIRM_TOOLS else "allow"
    _audit(
        db, request, action="desktop.tool.authorize", actor=current_user,
        result=decision, tool=body.tool,
        detail={"permission": perm, "decision": decision, "origin": body.origin},
    )
    return AuthorizeResponse(
        decision=decision, permission=perm,
        reason="需要人工确认后执行" if decision == "approval" else "",
    )


@router.get("/catalog")
def catalog(
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
) -> dict[str, Any]:
    """Role-filtered catalog of installable Skills and MCP servers.

    ``runtime`` tells the client where an installed item executes:
    ``local`` for stdio MCP and Skills that touch local files, ``cloud`` for
    HTTP MCP and server-side Skills.
    """
    can_skill = has_permission(db, current_user, "desktop:skill_install")
    can_mcp = has_permission(db, current_user, "desktop:mcp_install")

    installed = db.scalars(
        select(UserInstalledExtensionModel).where(UserInstalledExtensionModel.user_id == current_user.id)
    ).all()
    installed_skill_ids = {row.item_id for row in installed if row.kind == "skill"}
    installed_mcp_ids = [row.item_id for row in installed if row.kind == "mcp"]

    skills: list[dict[str, Any]] = []
    if can_skill:
        from app.services.skill_service import SkillService

        rows = db.scalars(
            select(SkillModel).where(SkillModel.enabled.is_(True)).order_by(SkillModel.name)
        ).all()
        skills = [
            {
                "id": s.id, "slug": s.slug, "name": s.name,
                "description": s.description, "version": s.version,
                "runtime": "local" if s.visibility == "private" else "cloud",
                "permission": "desktop:skill_install",
                # Only installed skills expose their SKILL.md body. The local
                # runtime injects it into the agent instruction so installation
                # actually changes model behaviour.
                "instruction": (
                    SkillService.read_instruction(s.root_dir)[:32000]
                    if s.id in installed_skill_ids else None
                ),
            }
            for s in rows
        ]

    mcps: list[dict[str, Any]] = []
    if can_mcp:
        rows = db.scalars(
            select(MCPServerModel).where(MCPServerModel.enabled.is_(True)).order_by(MCPServerModel.name)
        ).all()
        for m in rows:
            try:
                args = json.loads(m.args_json or "[]")
            except ValueError:
                args = []
            runtime = "local" if m.transport == "stdio" else "cloud"
            mcps.append({
                "id": m.id, "name": m.name, "description": m.description,
                "transport": m.transport, "runtime": runtime,
                "command": m.command, "args": args,
                "url": m.url, "permission": "desktop:mcp_install",
            })

    # The desktop client syncs the server's primary chat model from the catalog
    # so there is no hard-coded or user-selectable model on the client.
    from app.api.v1.endpoints.desktop_model import server_chat_model

    try:
        model_info = server_chat_model()
    except HTTPException:
        model_info = {"model": "", "provider": ""}
    return {
        "skills": skills,
        "mcp_servers": mcps,
        "can_install_skill": can_skill,
        "can_install_mcp": can_mcp,
        "installed_skills": sorted(installed_skill_ids),
        "installed_mcp": installed_mcp_ids,
        "model": model_info["model"],
        "provider": model_info["provider"],
    }


class InstallRequest(BaseModel):
    kind: str = Field(..., pattern="^(skill|mcp)$")
    item_id: int = Field(..., gt=0)
    installed: bool = True


@router.post("/install", status_code=204)
def install_extension(
    body: InstallRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
) -> None:
    """Install or uninstall one catalog item, gated by the user's role."""
    perm = "desktop:skill_install" if body.kind == "skill" else "desktop:mcp_install"
    if not has_permission(db, current_user, perm):
        _audit(
            db, request, action="desktop.extension.install", actor=current_user,
            result="deny", detail={"kind": body.kind, "item_id": body.item_id, "permission": perm},
        )
        raise HTTPException(status_code=403, detail=f"当前角色缺少权限点 {perm}")

    model = SkillModel if body.kind == "skill" else MCPServerModel
    item = db.get(model, body.item_id)
    if item is None or not item.enabled:
        raise HTTPException(status_code=404, detail="目录项不存在或已停用")

    row = db.scalar(
        select(UserInstalledExtensionModel).where(
            UserInstalledExtensionModel.user_id == current_user.id,
            UserInstalledExtensionModel.kind == body.kind,
            UserInstalledExtensionModel.item_id == body.item_id,
        )
    )
    if body.installed and row is None:
        db.add(UserInstalledExtensionModel(
            user_id=current_user.id, kind=body.kind, item_id=body.item_id
        ))
    elif not body.installed and row is not None:
        db.delete(row)
    db.commit()
    _audit(
        db, request, action="desktop.extension.install", actor=current_user,
        result="allow" if body.installed else "uninstall",
        detail={"kind": body.kind, "item_id": body.item_id, "permission": perm},
    )


@router.get("/update")
def desktop_update(current_user: UserModel = Depends(get_current_user)) -> dict[str, Any]:
    """Advertise the configured desktop release, if any.

    Administrators set ``AGENTICOS_DESKTOP_UPDATE_VERSION`` and optionally
    ``AGENTICOS_DESKTOP_UPDATE_URL`` plus ``AGENTICOS_DESKTOP_UPDATE_NOTES``.
    The client compares the version with its own and guides the user to the
    download URL; it never auto-installs unsigned binaries.
    """
    version = (os.getenv("AGENTICOS_DESKTOP_UPDATE_VERSION") or "").strip()
    return {
        "version": version or None,
        "download_url": (os.getenv("AGENTICOS_DESKTOP_UPDATE_URL") or "").strip() or None,
        "notes": (os.getenv("AGENTICOS_DESKTOP_UPDATE_NOTES") or "").strip(),
    }


@router.post("/audit", status_code=204)
def record_audit(
    body: AuditEvent,
    request: Request,
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
) -> None:
    """Accept execution audit records from the local runtime."""
    _audit(
        db, request, action=f"desktop.{body.action}", actor=current_user,
        result=body.result, tool=body.tool, detail=body.detail,
    )
