"""回收站：列出/恢复/物理清除软删除的业务数据。

权限：全部走 ``system:dangerous``（管理员高危操作）。普通用户看不到入口。

设计：
- 只暴露有恢复意义的顶级实体（不含审计/日志/会话/关联表）；
- 列表必须 ``execution_options(include_deleted=True)`` 绕过 Session 全局软删过滤；
- 恢复时若唯一键被新数据占用，返回 409（不覆盖）；
- purge 是真正的物理删除，不可恢复。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_perm
from app.db.models import (
    AnnouncementModel,
    ApiKeyModel,
    AgentProfileModel,
    ExternalSystemModel,
    KnowledgeBaseModel,
    MCPServerModel,
    SkillModel,
    UserModel,
)
from app.services.soft_delete import restore

router = APIRouter(prefix="/recycle-bin", tags=["RecycleBin"])

# 类型白名单：ORM 类 + 可展示名称字段 + 恢复/清除时一并处理的外键从属表
_RESOURCES: dict[str, dict[str, Any]] = {
    "user": {"model": UserModel, "label": "用户", "name": "email"},
    "api_key": {"model": ApiKeyModel, "label": "API Key", "name": "name"},
    "agent_profile": {"model": AgentProfileModel, "label": "智能体", "name": "name"},
    "skill": {"model": SkillModel, "label": "技能", "name": "name"},
    "knowledge_base": {"model": KnowledgeBaseModel, "label": "知识库", "name": "name"},
    "announcement": {"model": AnnouncementModel, "label": "公告", "name": "title"},
    "mcp_server": {"model": MCPServerModel, "label": "MCP 服务", "name": "name"},
    "external_system": {"model": ExternalSystemModel, "label": "集成", "name": "name"},
}


def _resource(kind: str) -> dict[str, Any]:
    cfg = _RESOURCES.get(kind)
    if cfg is None:
        raise HTTPException(status_code=400, detail=f"不支持的回收站类型：{kind}")
    return cfg


def _describe(row: Any, cfg: dict[str, Any], kind: str) -> dict[str, Any]:
    name_field = cfg["name"]
    name = getattr(row, name_field, None) or f"#{getattr(row, 'id', '?')}"
    deleted_at: datetime | None = getattr(row, "deleted_at", None)
    return {
        "kind": kind,
        "id": row.id,
        "label": cfg["label"],
        "name": str(name),
        "deleted_at": deleted_at.isoformat() if deleted_at else None,
        "deleted_by": getattr(row, "deleted_by", None),
    }


@router.get("", summary="回收站列表")
def list_recycle_bin(
    kind: str | None = Query(default=None, description="按类型过滤"),
    limit: int = Query(default=50, ge=1, le=200),
    _: Any = Depends(require_perm("system:dangerous")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    kinds = [kind] if kind else list(_RESOURCES)
    items: list[dict[str, Any]] = []
    for k in kinds:
        cfg = _resource(k)
        model = cfg["model"]
        rows = db.scalars(
            select(model)
            .where(model.deleted_at.is_not(None))
            .order_by(model.deleted_at.desc())
            .limit(limit)
            .execution_options(include_deleted=True)
        ).all()
        items.extend(_describe(row, cfg, k) for row in rows)
    items.sort(key=lambda x: x["deleted_at"] or "", reverse=True)
    return {"items": items[:limit], "total": len(items)}


class RestoreRequest(BaseModel):
    kind: str
    id: int


@router.post("/restore", summary="从回收站恢复")
def restore_item(
    payload: RestoreRequest,
    current_user: Any = Depends(require_perm("system:dangerous")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    cfg = _resource(payload.kind)
    model = cfg["model"]
    row = db.scalar(
        select(model)
        .where(model.id == payload.id, model.deleted_at.is_not(None))
        .execution_options(include_deleted=True)
    )
    if row is None:
        raise HTTPException(status_code=404, detail="回收站中不存在该项")

    # 用户软删时 email 被改写成 `<email>-deleted-<id>` 且 is_active=False
    # （见 users.py delete_user）。只清 deleted_at 不还原这两项的话，
    # 恢复出来的账号邮箱是坏的、且仍是禁用态 → 永久登不上。
    # 这里显式还原，并做唯一键占用检查（docstring 第 8 行的承诺）。
    if payload.kind == "user":
        original_email = _restore_user_identity(row, db)
        if original_email is None:
            raise HTTPException(
                status_code=409,
                detail="原邮箱已被其他账号占用，无法恢复；请先处理邮箱冲突",
            )
    restore(row, db, actor_id=current_user.id)
    db.commit()
    return {"ok": True, "kind": payload.kind, "id": payload.id}


def _restore_user_identity(row: Any, db: Session) -> str | None:
    """还原软删用户的 email 与 is_active。返回还原后的 email；冲突返回 None。

    软删时 email 被改成 `<原邮箱>-deleted-<id>`，这里剥掉后缀还原。
    若原名已被新注册的用户占用，返回 None（调用方转 409），不做覆盖。
    """
    import re

    scrambled = str(getattr(row, "email", "") or "")
    match = re.match(r"^(.*)-deleted-(\d+)$", scrambled)
    original = match.group(1) if match else scrambled
    if not original:
        return None

    # 唯一键冲突检查（排除自己）
    occupied = db.scalar(
        select(UserModel.id).where(
            func.lower(UserModel.email) == original.lower(),
            UserModel.id != row.id,
        )
    )
    if occupied is not None:
        return None

    row.email = original
    row.is_active = True
    return original


class PurgeRequest(BaseModel):
    kind: str
    id: int


@router.delete("/purge", summary="物理清除（不可恢复）")
def purge_item(
    payload: PurgeRequest,
    _: Any = Depends(require_perm("system:dangerous")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    cfg = _resource(payload.kind)
    model = cfg["model"]
    row = db.scalar(
        select(model)
        .where(model.id == payload.id, model.deleted_at.is_not(None))
        .execution_options(include_deleted=True)
    )
    if row is None:
        raise HTTPException(status_code=404, detail="回收站中不存在该项")
    # 用户是"有历史依赖"的实体：直接硬删会撞 agent_sessions.user_id /
    # kb_documents.uploaded_by 等外键 → 500。这里先检查依赖，有则返回 409
    # 明确拒绝（用户类型永久只允许软删，purge 需先清理子表）。
    if payload.kind == "user" and _user_has_dependencies(db, row.id):
        raise HTTPException(
            status_code=409,
            detail="该用户仍有会话/知识库等历史数据，无法物理清除；请先清理其数据",
        )
    db.execute(delete(model).where(model.id == payload.id))
    db.commit()
    return {"ok": True, "kind": payload.kind, "id": payload.id}


def _user_has_dependencies(db: Session, user_id: int) -> bool:
    """用户是否还有会阻塞物理删除的外键依赖。"""
    from app.db.models import (
        AgentProfileModel,
        AgentSessionModel,
        ApiKeyModel,
        KnowledgeBaseModel,
        MemoryModel,
        UserEmailCredentialsModel,
    )

    for model, column in (
        (AgentSessionModel, AgentSessionModel.user_id),
        (AgentProfileModel, AgentProfileModel.owner_id),
        (ApiKeyModel, ApiKeyModel.user_id),
        (KnowledgeBaseModel, KnowledgeBaseModel.owner_id),
        (UserEmailCredentialsModel, UserEmailCredentialsModel.user_id),
        (MemoryModel, MemoryModel.user_id),
    ):
        try:
            found = db.scalar(select(model.id).where(column == user_id).limit(1))
            if found is not None:
                return True
        except Exception:  # noqa: BLE001 —— 某表列不存在则跳过（跨版本兼容）
            continue
    return False
