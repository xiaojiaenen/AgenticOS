"""LLMOps 端点：运行追踪 / 消息反馈 / Prompt 版本 / 发布为应用 / 评测。

路由规划：
- /agent/traces*            运行追踪（登录；admin 全量，普通用户仅本人）
- /agent/feedback           消息标注（👍/👎 + 备注）
- /agent/profiles/*/versions*  Prompt 版本历史与回滚
- /agent/profiles/*/publish    一键发布为独立应用
- /agent/evals/*            评测数据集与运行
- /public/agents/{slug}*    公开聊天页 / 嵌入 widget（无需登录）
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from fastapi.responses import HTMLResponse, PlainTextResponse, StreamingResponse
from sqlalchemy import delete, func, select

from app.core.roles import is_admin_like
from app.api.deps import get_current_user, require_any_perm, require_perm
from app.api.v1.endpoints.agent import _format_sse
from app.core.config import get_settings
from app.db.models import (
    AgentProfileModel,
    AgentRunTraceModel,
    EvalCaseModel,
    EvalDatasetModel,
    EvalRunModel,
    UserModel,
)
from app.db.session import create_db_session
from app.schemas.agent import AgentStreamRequest
from app.services.agent import AgentService, get_agent_service
from app.services.agent_profile_service import AgentProfileService
from app.services.permission_checker import has_permission
from app.services.ownership import can_access_resource

_logger = logging.getLogger("llmops.api")

router = APIRouter()


def _can_read_all_traces(db, user: UserModel) -> bool:
    """是否能看**全量**运行追踪/标注：需 audit:stats（平台级行为分析）。

    - ``audit:logs`` = 能看运行追踪（每个人的 trace 页都能看自己的）；
    - ``audit:stats`` = 能看全站用户行为分析 → 才放行跨用户全量追踪。

    开发者只授予 audit:logs：可进运行追踪页但只看自己的数据，符合
    「开发者只看自己内容」的最小权限。
    """
    from app.services.permission_checker import has_permission

    return has_permission(db, user, "audit:stats")


# ────────────────────────── 运行追踪 ──────────────────────────


def _trace_summary(row: AgentRunTraceModel) -> dict[str, Any]:
    return {
        "id": row.id,
        "session_id": row.session_id,
        "user_id": row.user_id,
        "agent_profile_id": row.agent_profile_id,
        "mode": row.mode,
        "status": row.status,
        "text_chars": row.text_chars,
        "reasoning_chars": row.reasoning_chars,
        "tool_calls": row.tool_calls,
        "input_tokens": row.input_tokens,
        "output_tokens": row.output_tokens,
        "latency_ms": row.latency_ms,
        "error": row.error,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
    }


@router.get("/agent/traces", summary="运行追踪列表")
async def list_traces(
    session_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_user: UserModel = Depends(get_current_user),
) -> dict:
    from sqlalchemy import func

    with create_db_session() as db:
        stmt = select(AgentRunTraceModel).order_by(
            AgentRunTraceModel.started_at.desc(), AgentRunTraceModel.id.desc()
        )
        count_stmt = select(func.count(AgentRunTraceModel.id))
        if not _can_read_all_traces(db, current_user):
            stmt = stmt.where(AgentRunTraceModel.user_id == current_user.id)
            count_stmt = count_stmt.where(AgentRunTraceModel.user_id == current_user.id)
        if session_id:
            stmt = stmt.where(AgentRunTraceModel.session_id == session_id)
            count_stmt = count_stmt.where(AgentRunTraceModel.session_id == session_id)
        total = db.scalar(count_stmt) or 0
        rows = db.scalars(stmt.offset(offset).limit(limit)).all()
    return {"items": [_trace_summary(r) for r in rows], "total": total}


@router.get("/agent/traces/trend", summary="运行趋势聚合（按天）")
async def traces_trend(
    days: int = Query(default=7, ge=1, le=90),
    current_user: UserModel = Depends(get_current_user),
) -> dict:
    """按天聚合最近 N 天的 run 指标：次数、平均/P95 耗时、token、工具调用、失败数。

    行数规模（每 run 一行、每天几十~几百行）用 Python 聚合足够，
    不为跨方言的日期函数（MySQL DATE() vs SQLite date()）引入分叉。
    """
    import datetime as _dt
    import statistics

    from app.core.timezone import app_now

    since = app_now() - _dt.timedelta(days=days)
    with create_db_session() as db:
        stmt = select(
            AgentRunTraceModel.started_at,
            AgentRunTraceModel.latency_ms,
            AgentRunTraceModel.input_tokens,
            AgentRunTraceModel.output_tokens,
            AgentRunTraceModel.tool_calls,
            AgentRunTraceModel.status,
        ).where(AgentRunTraceModel.started_at >= since)
        if not _can_read_all_traces(db, current_user):
            stmt = stmt.where(AgentRunTraceModel.user_id == current_user.id)
        rows = db.execute(stmt).all()

    buckets: dict[str, dict[str, Any]] = {}
    for started_at, latency, inp, outp, tools, status in rows:
        day = started_at.date().isoformat() if started_at else "unknown"
        bucket = buckets.setdefault(day, {
            "date": day, "runs": 0, "errors": 0,
            "latencies": [], "tokens": 0, "tool_calls": 0,
        })
        bucket["runs"] += 1
        if status == "error":
            bucket["errors"] += 1
        bucket["latencies"].append(latency or 0)
        bucket["tokens"] += (inp or 0) + (outp or 0)
        bucket["tool_calls"] += tools or 0

    items = []
    for day in sorted(buckets):
        b = buckets[day]
        lats = b.pop("latencies")
        b["avg_latency_ms"] = int(statistics.mean(lats)) if lats else 0
        b["p95_latency_ms"] = int(statistics.quantiles(lats, n=20)[18]) if len(lats) >= 20 else (max(lats) if lats else 0)
        items.append(b)
    return {"items": items, "days": days}


@router.get("/agent/traces/{trace_id}", summary="运行追踪详情（步骤瀑布）")
async def get_trace(trace_id: int, current_user: UserModel = Depends(get_current_user)) -> dict:
    with create_db_session() as db:
        row = db.get(AgentRunTraceModel, trace_id)
        can_read_all = _can_read_all_traces(db, current_user)
    if row is None:
        raise HTTPException(status_code=404, detail="trace not found")
    if not can_read_all and row.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="无权查看该追踪")
    data = _trace_summary(row)
    data["steps"] = json.loads(row.steps_json or "[]")
    return data


# ────────────────────────── 消息标注 ──────────────────────────


class FeedbackRequest(dict):
    pass


@router.post("/agent/feedback", summary="对一条 AI 回复点赞/点踩")
async def submit_feedback(
    payload: dict[str, Any],
    current_user: UserModel = Depends(get_current_user),
) -> dict:
    from app.core.timezone import app_now
    from app.db.models import AgentMessageFeedbackModel
    from app.db.session import create_db_session

    session_id = str(payload.get("session_id") or "").strip()
    rating = str(payload.get("rating") or "").strip()
    if not session_id or rating not in ("up", "down"):
        raise HTTPException(status_code=422, detail="session_id 与 rating(up|down) 必填")
    with create_db_session() as db:
        row = AgentMessageFeedbackModel(
            session_id=session_id,
            user_id=current_user.id,
            message_index=int(payload.get("message_index") or 0),
            message_fingerprint=str(payload.get("fingerprint") or "")[:64] or None,
            rating=rating,
            comment=str(payload.get("comment") or "")[:2000] or None,
            created_at=app_now(),
        )
        db.add(row)
        db.commit()
        return {"success": True, "id": row.id}


@router.get("/agent/feedback", summary="消息标注列表（admin 全量）")
async def list_feedback(
    session_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    current_user: UserModel = Depends(get_current_user),
) -> dict:
    from sqlalchemy import func

    from app.db.models import AgentMessageFeedbackModel
    from app.db.session import create_db_session

    with create_db_session() as db:
        stmt = select(AgentMessageFeedbackModel).order_by(
            AgentMessageFeedbackModel.created_at.desc()
        )
        count_stmt = select(func.count(AgentMessageFeedbackModel.id))
        if not _can_read_all_traces(db, current_user):
            stmt = stmt.where(AgentMessageFeedbackModel.user_id == current_user.id)
            count_stmt = count_stmt.where(AgentMessageFeedbackModel.user_id == current_user.id)
        if session_id:
            stmt = stmt.where(AgentMessageFeedbackModel.session_id == session_id)
            count_stmt = count_stmt.where(AgentMessageFeedbackModel.session_id == session_id)
        total = db.scalar(count_stmt) or 0
        rows = db.scalars(stmt.limit(limit)).all()
    return {
        "items": [
            {
                "id": r.id,
                "session_id": r.session_id,
                "user_id": r.user_id,
                "message_index": r.message_index,
                "fingerprint": r.message_fingerprint,
                "rating": r.rating,
                "comment": r.comment,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ],
        "total": total,
    }


# ────────────────────────── Prompt 版本 ──────────────────────────


def _load_profile_owned(profile_id: int, current_user: UserModel) -> AgentProfileModel:
    with create_db_session() as db:
        profile = db.get(AgentProfileModel, profile_id)
        if profile is None:
            raise HTTPException(status_code=404, detail="agent profile not found")
        # 统一归属判定（§8.7）：管理员可越过；无归属（owner_id=None）按
        # 「私有资源归属丢失 → 拒绝」处理（allow_unowned=False）。
        if not can_access_resource(
            owner_id=profile.owner_id,
            user_id=current_user.id,
            is_admin=is_admin_like(current_user.role),
            allow_unowned=False,
        ):
            raise HTTPException(status_code=403, detail="无权管理该智能体")
        return profile


@router.post("/agent/profiles/{profile_id}/versions/save", summary="保存当前配置为版本")
async def save_version(
    profile_id: int,
    payload: dict[str, Any] | None = None,
    current_user: UserModel = Depends(require_any_perm("agent:edit", "agent:create")),
) -> dict:
    _load_profile_owned(profile_id, current_user)
    version = AgentProfileService().save_profile_version(
        profile_id,
        created_by=current_user.id,
        note=(payload or {}).get("note"),
    )
    if version is None:
        raise HTTPException(status_code=404, detail="agent profile not found")
    return {"success": True, "version": version}


@router.get("/agent/profiles/{profile_id}/versions", summary="版本列表")
async def list_versions(profile_id: int, current_user: UserModel = Depends(require_any_perm("agent:edit", "agent:create"))) -> dict:
    _load_profile_owned(profile_id, current_user)
    return {"items": AgentProfileService().list_profile_versions(profile_id)}


@router.get("/agent/profiles/{profile_id}/versions/{version}", summary="版本详情")
async def get_version(profile_id: int, version: int, current_user: UserModel = Depends(require_any_perm("agent:edit", "agent:create"))) -> dict:
    _load_profile_owned(profile_id, current_user)
    data = AgentProfileService().get_profile_version(profile_id, version)
    if data is None:
        raise HTTPException(status_code=404, detail="version not found")
    return data


@router.post("/agent/profiles/{profile_id}/versions/{version}/restore", summary="回滚到指定版本")
async def restore_version(
    profile_id: int, version: int, current_user: UserModel = Depends(require_any_perm("agent:edit", "agent:create"))
) -> dict:
    _load_profile_owned(profile_id, current_user)
    ok = AgentProfileService().restore_profile_version(profile_id, version)
    if not ok:
        raise HTTPException(status_code=404, detail="version not found")
    return {"success": True}


# ────────────────────────── 发布为应用 ──────────────────────────


def _publish_config_of(profile: AgentProfileModel) -> dict[str, Any]:
    try:
        data = json.loads(profile.publish_config_json or "{}")
    except json.JSONDecodeError:
        data = {}
    return data if isinstance(data, dict) else {}


# 发布配置的合法字段与边界。访客可见，所以要限制长度/数量，
# 避免发布者塞入超长文案或几百个建议项撑爆公开页。
_PUBLIC_THEMES = frozenset({"auto", "light", "dark"})


def _normalize_publish_config(config: dict[str, Any], body: dict[str, Any], profile: AgentProfileModel) -> dict[str, Any]:
    """把发布请求归一化进 config（原地修改并返回）。

    决策（2026-12-04）：公开页**不做速率限流**，所以这里没有 rate_limit 字段。
    唯一的用量闸是 daily_quota（发布者每日 token 上限）与平台全局额度取小。
    """
    config["title"] = str(body.get("title") or profile.name)[:60]
    config["welcome"] = str(body.get("welcome") or "")[:500]

    access_code = str(body.get("access_code") or "").strip()
    if access_code:
        config["access_code"] = access_code[:128]
    elif "access_code" in body:  # 显式传空 = 清除访问码
        config.pop("access_code", None)

    # 建议追问：最多 6 条，每条 80 字
    if "suggestions" in body:
        raw = body.get("suggestions")
        suggestions: list[str] = []
        if isinstance(raw, list):
            for item in raw[:6]:
                text = str(item).strip()[:80]
                if text:
                    suggestions.append(text)
        config["suggestions"] = suggestions

    # 主题：auto/light/dark
    if "theme" in body:
        theme = str(body.get("theme") or "auto").strip().lower()
        config["theme"] = theme if theme in _PUBLIC_THEMES else "auto"

    # 允许访客上传附件
    if "allow_upload" in body:
        config["allow_upload"] = bool(body.get("allow_upload"))

    # 是否显示平台品牌标识
    if "show_branding" in body:
        config["show_branding"] = bool(body.get("show_branding"))

    # 每日 token 上限（可选；0/缺省 = 走平台全局额度）
    if "daily_quota" in body:
        try:
            quota = int(body.get("daily_quota") or 0)
        except (TypeError, ValueError):
            quota = 0
        config["daily_quota"] = max(0, min(quota, 100_000_000))

    return config


@router.post("/agent/profiles/{profile_id}/publish", summary="一键发布为独立应用")
async def publish_profile(
    profile_id: int,
    payload: dict[str, Any] | None = None,
    current_user: UserModel = Depends(require_any_perm("agent:edit", "agent:create")),
) -> dict:
    profile = _load_profile_owned(profile_id, current_user)
    config = _publish_config_of(profile)
    body = payload or {}
    _normalize_publish_config(config, body, profile)

    with create_db_session() as db:
        row = db.get(AgentProfileModel, profile_id)
        row.published = True
        if not row.publish_slug:
            row.publish_slug = secrets.token_urlsafe(9)
        row.publish_config_json = json.dumps(config, ensure_ascii=False)
        db.commit()
        slug = row.publish_slug
    return {
        "success": True,
        "slug": slug,
        "chat_url": f"/app/{slug}",
        "widget_url": f"/api/v1/public/agents/{slug}/widget.js",
    }


@router.delete("/agent/profiles/{profile_id}/publish", summary="下线已发布的应用")
async def unpublish_profile(profile_id: int, current_user: UserModel = Depends(require_any_perm("agent:edit", "agent:create"))) -> dict:
    profile = _load_profile_owned(profile_id, current_user)
    with create_db_session() as db:
        row = db.get(AgentProfileModel, profile_id)
        row.published = False
        db.commit()
    return {"success": True}


@router.get("/agent/profiles/{profile_id}/publish", summary="查看发布状态")
async def publish_status(profile_id: int, current_user: UserModel = Depends(require_any_perm("agent:edit", "agent:create"))) -> dict:
    profile = _load_profile_owned(profile_id, current_user)
    config = _publish_config_of(profile)
    return {
        "published": profile.published,
        "slug": profile.publish_slug,
        "chat_url": f"/app/{profile.publish_slug}" if profile.publish_slug else None,
        "config": {
            "title": config.get("title", profile.name),
            "welcome": config.get("welcome", ""),
            "has_access_code": bool(config.get("access_code")),
            # 2.11 完整配置回显（前端编辑表单要用）
            "suggestions": config.get("suggestions") or [],
            "theme": config.get("theme") or "auto",
            "allow_upload": bool(config.get("allow_upload", False)),
            "show_branding": bool(config.get("show_branding", True)),
            "daily_quota": int(config.get("daily_quota") or 0),
        },
    }


@router.get("/admin/published-agents", summary="管理端：全部已公开智能体")
async def admin_list_published_agents(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_user: UserModel = Depends(require_perm("agent:edit")),
) -> dict:
    """列出所有已发布为公开应用的智能体（决策 2.12）。

    此前只有所有者能查自己的 publish_status，管理员看不到"哪些智能体被公开了"。
    只返回管理需要的最小字段，不吐 system_prompt / 配置全文。
    """
    with create_db_session() as db:
        rows = db.scalars(
            select(AgentProfileModel)
            .where(AgentProfileModel.published.is_(True))
            .order_by(AgentProfileModel.id.desc())
            .limit(limit)
            .offset(offset)
        ).all()
        total = db.scalar(
            select(func.count()).select_from(AgentProfileModel).where(AgentProfileModel.published.is_(True))
        )
        items = []
        for row in rows:
            owner = db.get(UserModel, row.owner_id) if row.owner_id else None
            cfg = _publish_config_of(row)
            items.append({
                "profile_id": row.id,
                "name": row.name,
                "slug": row.publish_slug,
                "chat_url": f"/app/{row.publish_slug}" if row.publish_slug else None,
                "owner_id": row.owner_id,
                "owner_email": owner.email if owner else None,
                "title": cfg.get("title") or row.name,
                "require_code": bool(cfg.get("access_code")),
                "enabled": bool(row.enabled),
                "daily_quota": int(cfg.get("daily_quota") or 0),
            })
    return {"items": items, "total": int(total or 0), "limit": limit, "offset": offset}


# ────────────────────────── 公开访问（无需登录）──────────────────────────


def _published_agent_by_slug(slug: str) -> tuple[AgentProfileModel, dict[str, Any]]:
    with create_db_session() as db:
        profile = db.scalar(
            select(AgentProfileModel).where(
                AgentProfileModel.publish_slug == slug,
                AgentProfileModel.published.is_(True),
                AgentProfileModel.enabled.is_(True),
            )
        )
    if profile is None:
        raise HTTPException(status_code=404, detail="应用不存在或已下线")
    return profile, _publish_config_of(profile)


@router.get("/agent/profiles/{profile_id}/publish/stats", summary="发布者：公开应用用量统计")
async def published_agent_stats(
    profile_id: int,
    days: int = Query(default=7, ge=1, le=90),
    current_user: UserModel = Depends(require_any_perm("agent:edit", "agent:create")),
) -> dict:
    """公开应用的用量看板（Batch 7.5）。

    只看自己的已发布智能体（_load_profile_owned 保证归属）。
    统计口径：agent_usage_events 按 agent_profile_id 过滤（公开会话的 usage
    已归属到该 profile），"对话数" 用 distinct session_id。
    """
    profile = _load_profile_owned(profile_id, current_user)
    if not profile.published or not profile.publish_slug:
        raise HTTPException(status_code=404, detail="该智能体尚未发布为公开应用")

    from datetime import timedelta

    from app.core.timezone import app_now
    from app.db.models import AgentUsageEventModel

    since = app_now() - timedelta(days=days)
    with create_db_session() as db:
        rows = db.execute(
            select(
                func.date(AgentUsageEventModel.created_at).label("day"),
                func.count(AgentUsageEventModel.id).label("runs"),
                func.count(func.distinct(AgentUsageEventModel.session_id)).label("conversations"),
                func.coalesce(func.sum(AgentUsageEventModel.input_tokens), 0).label("input_tokens"),
                func.coalesce(func.sum(AgentUsageEventModel.output_tokens), 0).label("output_tokens"),
            )
            .where(
                AgentUsageEventModel.agent_profile_id == profile_id,
                AgentUsageEventModel.created_at >= since,
            )
            .group_by(func.date(AgentUsageEventModel.created_at))
            .order_by(func.date(AgentUsageEventModel.created_at).asc())
        ).all()
        daily = [
            {
                "date": str(r.day),
                "runs": int(r.runs),
                "conversations": int(r.conversations),
                "tokens": int(r.input_tokens or 0) + int(r.output_tokens or 0),
            }
            for r in rows
        ]

    return {
        "profile_id": profile_id,
        "slug": profile.publish_slug,
        "days": days,
        "runs": sum(d["runs"] for d in daily),
        "conversations": sum(d["conversations"] for d in daily),
        "tokens": sum(d["tokens"] for d in daily),
        "daily": daily,
    }


@router.get("/public/agents/{slug}", summary="已发布应用信息（公开）")
async def public_agent_info(slug: str) -> dict:
    profile, config = _published_agent_by_slug(slug)
    return {
        "name": config.get("title") or profile.name,
        "avatar": profile.avatar,
        "welcome": config.get("welcome", ""),
        "require_code": bool(config.get("access_code")),
        # 发布者配置（2.11）。只暴露访客需要的字段，不吐 profile 全文。
        "suggestions": config.get("suggestions") or [],
        "theme": config.get("theme") if config.get("theme") in _PUBLIC_THEMES else "auto",
        "allow_upload": bool(config.get("allow_upload", False)),
        "show_branding": bool(config.get("show_branding", True)),
        # OpenGraph 分享卡（7.6）：社交平台抓取需要这些字段。
        "description": _og_description(config),
        "og_image": _og_image_url(profile, config),
    }


def _og_description(config: dict[str, Any]) -> str:
    """分享卡描述：发布者简介 → welcome 首句 → 通用文案。"""
    for key in ("description", "welcome"):
        value = config.get(key)
        if isinstance(value, str) and value.strip():
            text = value.strip()
            for sep in ("。", "！", "？", "\n", ". "):
                idx = text.find(sep)
                if 0 < idx < 120:
                    return text[: idx + 1]
            return text[:120]
    return "基于 AgenticOS 构建的 AI 智能体，打开即可对话。"


def _og_image_url(profile, config: dict[str, Any]) -> str | None:
    """分享卡配图：发布者封面 → 智能体头像（只接受绝对 URL）。

    社交爬虫要求 og:image 是可公开访问的绝对地址，相对路径会被忽略。
    """
    for candidate in (config.get("cover_image"), config.get("og_image"), profile.avatar):
        if isinstance(candidate, str) and candidate.startswith(("http://", "https://")):
            return candidate
    return None


@router.get("/public/agents/{slug}/og", summary="分享卡 HTML（服务端渲染，供社交爬虫）")
async def public_agent_og_html(slug: str) -> Response:
    """给社交爬虫返回带 OpenGraph 的极小 HTML。

    为什么必须服务端渲染：Twitter/微信/钉钉的抓取器**不执行 JS**，
    SPA 里用 JS 改 <meta> 它们看不到。nginx 按 User-Agent 把 bot 分流到
    本端点，真人用户仍走前端 SPA。
    """
    from html import escape

    profile, config = _published_agent_by_slug(slug)
    title = str(config.get("title") or profile.name or "AI 智能体")
    description = _og_description(config)
    image = _og_image_url(profile, config)
    settings = get_settings()
    base = (getattr(settings, "frontend_base_url", "") or "").rstrip("/")

    meta_lines = [
        '<meta property="og:type" content="website" />',
        f'<meta property="og:title" content="{escape(title)}" />',
        f'<meta property="og:description" content="{escape(description)}" />',
        f'<meta name="twitter:card" content="{"summary_large_image" if image else "summary"}" />',
        f'<meta name="twitter:title" content="{escape(title)}" />',
        f'<meta name="twitter:description" content="{escape(description)}" />',
    ]
    if image:
        meta_lines.append(f'<meta property="og:image" content="{escape(image)}" />')
        meta_lines.append(f'<meta name="twitter:image" content="{escape(image)}" />')
    if base:
        meta_lines.append(f'<meta property="og:url" content="{escape(f"{base}/app/{slug}")}" />')

    html = (
        '<!doctype html><html lang="zh-CN"><head>'
        '<meta charset="utf-8" />'
        f"<title>{escape(title)}</title>"
        + "".join(meta_lines)
        + f'<meta http-equiv="refresh" content="0; url=/app/{escape(slug)}" />'
        "</head><body>"
        f'<a href="/app/{escape(slug)}">{escape(title)}</a>'
        "</body></html>"
    )
    return HTMLResponse(html, headers={"Cache-Control": "public, max-age=300"})


#: 公开页允许上传的扩展名（与主站附件白名单一致）。
_PUBLIC_UPLOAD_ALLOWED_EXT = frozenset({
    "txt", "md", "csv", "json", "pdf", "docx", "xlsx", "pptx",
    "png", "jpg", "jpeg", "webp", "gif",
})

#: 公开页上传单文件上限（比登录用户更严：匿名入口要防滥用）。
_PUBLIC_UPLOAD_MAX_BYTES = 10 * 1024 * 1024


@router.post("/public/agents/{slug}/upload", summary="公开页附件上传（受 allow_upload 控制）")
async def public_agent_upload(
    slug: str,
    file: UploadFile = File(...),
    session_token: str = Form(default=""),
    access_code: str = Form(default=""),
) -> dict[str, Any]:
    """匿名访客上传附件到自己的公开会话工作区。

    三道闸（缺一不可）：
    1. 发布者在配置里开启了 ``allow_upload``（默认关）；
    2. 访问码正确（若发布者设置了）；
    3. ``session_token`` 是本服务签发的、绑定本 slug 的会话 token
       —— 否则任何人都能往别人的公开会话里塞文件。
    """
    import asyncio
    import mimetypes
    import uuid as _uuid

    from app.core.data_path import uploads_dir
    from app.services.public_session import access_code_matches, resolve_session_from_token

    profile, config = _published_agent_by_slug(slug)
    if not bool(config.get("allow_upload", False)):
        raise HTTPException(status_code=403, detail="该应用未开启附件上传")
    if not access_code_matches(access_code, config.get("access_code")):
        raise HTTPException(status_code=403, detail="访问码错误")

    session_id = resolve_session_from_token(session_token, slug)
    if session_id is None:
        raise HTTPException(status_code=403, detail="会话无效，请刷新页面重试")

    if not file.filename:
        raise HTTPException(status_code=400, detail="文件名不能为空")
    safe_name = file.filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    ext = safe_name.rsplit(".", 1)[-1].lower() if "." in safe_name else ""
    if ext not in _PUBLIC_UPLOAD_ALLOWED_EXT:
        raise HTTPException(status_code=400, detail=f"不支持的文件类型：{ext or '未知'}")

    content = await file.read()
    if len(content) > _PUBLIC_UPLOAD_MAX_BYTES:
        raise HTTPException(status_code=413, detail="文件大小不能超过 10MB")

    # 公开会话的 user_id 用 0（不属于任何登录用户）；工作区按 session 隔离，
    # 与登录用户的工作区物理分开，避免匿名文件混进某个用户目录。
    upload_dir = uploads_dir(0, session_id, create=True)
    stored_name = f"{_uuid.uuid4().hex[:12]}_{safe_name}"
    stored_path = upload_dir / stored_name
    await asyncio.to_thread(stored_path.write_bytes, content)

    rel_path = None
    try:
        rel_path = str(stored_path.relative_to(upload_dir.parent))
    except ValueError:
        rel_path = None

    return {
        "filename": safe_name,
        "size": len(content),
        "mime_type": file.content_type
        or mimetypes.guess_type(safe_name)[0]
        or "application/octet-stream",
        "rel_path": rel_path,
        "session_id": session_id,
    }


@router.post(
    "/public/agents/{slug}/chat",
    summary="已发布应用对话（SSE，公开）",
    response_class=StreamingResponse,
)
async def public_agent_chat(
    slug: str,
    payload: dict[str, Any],
    agent_service: AgentService = Depends(get_agent_service),
) -> StreamingResponse:
    profile, config = _published_agent_by_slug(slug)

    from app.services.public_session import (
        access_code_matches,
        cap_max_steps,
        check_public_quota,
        issue_session_token,
        resolve_session_from_token,
    )

    # 访问码：常量时间比较，避免时序侧信道。
    # 决策（2026-12-04）：公开页**不做速率限流**，因此这里没有失败计数窗口。
    if not access_code_matches(payload.get("access_code"), config.get("access_code")):
        raise HTTPException(status_code=403, detail="访问码错误")

    message = str(payload.get("message") or "").strip()
    if not message:
        raise HTTPException(status_code=422, detail="message 必填")

    # ── 会话边界 ──────────────────────────────────────────────────────────
    # 客户端**不能**直接指定 session_id：匿名调用者传他人会话 id 会载入对方的
    # 全量历史、回传 metadata（含 user_email）、并把消息写进对方会话。
    # 只接受本服务签发的 token（绑定 slug），换回服务端认可的 session_id。
    incoming_token = str(payload.get("session_token") or "")
    session_id = resolve_session_from_token(incoming_token, slug) if incoming_token else None
    if incoming_token and session_id is None:
        # token 非法/过期：当作新会话处理（不报错，避免用户卡死）
        _logger.info("public chat: invalid session token, starting new session slug=%s", slug)
    if session_id is None:
        import uuid as _uuid

        session_id = f"pub-{slug}-{_uuid.uuid4().hex}"
    issued_token = issue_session_token(slug, session_id)

    # ── 配额：归属发布者 ──────────────────────────────────────────────────
    # 匿名访客不归属任何人；不计到发布者头上，公开入口就是一条"匿名、
    # 无上限、烧平台额度"的管子。超限在 LLM 调用之前拒绝（零上游成本）。
    owner_id = getattr(profile, "owner_id", None)
    try:
        app_daily_quota = int(config.get("daily_quota") or 0)
    except (TypeError, ValueError):
        app_daily_quota = 0
    try:
        await asyncio.to_thread(
            check_public_quota,
            owner_id,
            profile_id=profile.id,
            app_daily_quota=app_daily_quota,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc

    request = AgentStreamRequest(
        message=message,
        session_id=session_id,
        published_slug=slug,
        # 客户端可控的步数上限必须收敛到 profile / 全局上限之内
        max_steps=cap_max_steps(payload.get("max_steps"), profile_max_steps=profile.max_steps),
    )

    try:
        agent_service.ensure_ready()
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    async def event_stream():
        # 先把会话 token 发给前端：后续请求带上它才能续上同一会话。
        yield _format_sse("session", {"session_id": session_id, "session_token": issued_token})
        try:
            async for event in agent_service.stream_chat(request, None):
                yield _format_sse(event["event"], event["data"])
        except Exception as exc:
            _logger.exception("public chat fatal error: slug=%s", slug)
            yield _format_sse("error", {"message": str(exc), "session_id": session_id})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


_WIDGET_TEMPLATE = """(function () {
  if (window.__agenticosAgentLoaded) return;
  window.__agenticosAgentLoaded = true;
  var script = document.currentScript;
  var API = __API_BASE__;
  var SLUG = __SLUG__;
  // 宿主可用 data-* 配置；默认值保持向后兼容。
  //   data-position  right | left
  //   data-theme     auto | light | dark
  //   data-brand     任意 CSS 颜色（气泡底色）
  //   data-open      true = 首屏展开
  //   data-label     气泡的无障碍标签
  var cfg = {
    position: (script && script.getAttribute('data-position')) || 'right',
    theme: (script && script.getAttribute('data-theme')) || 'auto',
    brand: (script && script.getAttribute('data-brand')) || '#18181b',
    open: (script && script.getAttribute('data-open')) === 'true',
    label: (script && script.getAttribute('data-label')) || '打开智能助手'
  };
  var isLeft = cfg.position === 'left';
  var side = isLeft ? 'left' : 'right';
  var other = isLeft ? 'right' : 'left';

  // auto 主题跟随宿主 prefers-color-scheme
  var prefersDark = false;
  try {
    prefersDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
  } catch (e) {}
  var resolvedTheme = cfg.theme === 'auto' ? (prefersDark ? 'dark' : 'light') : cfg.theme;

  var style = document.createElement('style');
  style.textContent = [
    '.agos-launcher{position:fixed;' + side + ':24px;bottom:24px;z-index:2147483000;',
    'width:56px;height:56px;border-radius:50%;border:none;cursor:pointer;padding:0;',
    'box-shadow:0 8px 24px rgba(0,0,0,.2);background:' + cfg.brand + ';',
    'display:flex;align-items:center;justify-content:center;',
    'transition:transform .15s ease,box-shadow .15s ease;}',
    '.agos-launcher:hover{transform:translateY(-2px);box-shadow:0 12px 28px rgba(0,0,0,.26);}',
    '.agos-launcher:focus-visible{outline:2px solid ' + cfg.brand + ';outline-offset:3px;}',
    '.agos-launcher svg{width:24px;height:24px;fill:#fff;}',
    '.agos-frame{position:fixed;' + side + ':24px;bottom:92px;',
    'z-index:2147483000;width:400px;height:600px;max-height:calc(100vh - 120px);',
    'max-width:calc(100vw - 32px);border:none;border-radius:16px;',
    'box-shadow:0 12px 40px rgba(0,0,0,.25);display:none;background:' +
      (resolvedTheme === 'dark' ? '#18181b' : '#fff') + ';',
    'opacity:0;transform:translateY(8px);transition:opacity .18s ease,transform .18s ease;}',
    '.agos-frame.agos-open{display:block;opacity:1;transform:translateY(0);}',
    '@media (max-width:640px){.agos-frame{width:100vw;height:88vh;max-width:100vw;',
    'max-height:88vh;' + side + ':0;' + other + ':0;bottom:0;border-radius:16px 16px 0 0;}}',
    '@media (prefers-reduced-motion:reduce){',
    '.agos-launcher,.agos-frame{transition:none;}}'
  ].join('');
  document.head.appendChild(style);

  var btn = document.createElement('button');
  btn.className = 'agos-launcher';
  btn.type = 'button';
  btn.setAttribute('aria-label', cfg.label);
  btn.setAttribute('aria-expanded', 'false');
  // SVG 图标而非 emoji：跨平台一致，符合项目"克制装饰"原则。
  btn.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2C6.5 2 2 6.1 2 11.2c0 1.6.4 3.1 1.2 4.5L2 21l5.3-1.1c1.4.7 3 1.1 4.7 1.1 5.5 0 10-4.1 10-9.2S17.5 2 12 2z"/></svg>';

  var frame = document.createElement('iframe');
  frame.className = 'agos-frame';
  frame.title = cfg.label;
  // 懒加载：先不设 src（省一次完整 SPA 下载），首次打开才赋值。
  var embedUrl = API + '/app/' + SLUG + '?embed=1&theme=' + encodeURIComponent(resolvedTheme);
  // 安全：iframe 内容与宿主不同源（不给 allow-same-origin），
  // 模型生成的页面读不到宿主的 localStorage / cookie。
  frame.setAttribute('sandbox', 'allow-scripts allow-forms allow-popups allow-downloads allow-modals');
  frame.allow = 'clipboard-write';
  frame.referrerPolicy = 'no-referrer';
  var loaded = false;

  function ensureLoaded() {
    if (loaded) return;
    loaded = true;
    frame.src = embedUrl;
  }

  function setOpen(open) {
    if (open) ensureLoaded();
    frame.classList.toggle('agos-open', open);
    btn.setAttribute('aria-expanded', open ? 'true' : 'false');
    try {
      window.dispatchEvent(new CustomEvent('agenticos:widget-toggle', { detail: { open: open } }));
    } catch (e) {}
    // 通知 iframe（公开页据此暂停轮询/清理定时器）
    try {
      frame.contentWindow.postMessage({ type: 'agenticos:visibility', open: open }, '*');
    } catch (e) {}
  }
  function toggle() { setOpen(!frame.classList.contains('agos-open')); }
  btn.addEventListener('click', toggle);

  // 公开页 → 宿主的消息：
  //   agenticos:close   请求关闭
  //   agenticos:resize  请求高度（移动端全屏时用）
  window.addEventListener('message', function (e) {
    if (e.source !== frame.contentWindow || !e.data) return;
    var type = e.data.type;
    if (type === 'agenticos:close') {
      setOpen(false);
    } else if (type === 'agenticos:resize' && typeof e.data.height === 'number') {
      frame.style.height = Math.max(240, Math.min(e.data.height, window.innerHeight - 120)) + 'px';
    }
  });

  // Esc 关闭（键盘可达）
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && frame.classList.contains('agos-open')) setOpen(false);
  });

  if (cfg.open) setOpen(true);
  document.body.appendChild(btn);
  document.body.appendChild(frame);
})();
"""


@router.get("/public/agents/{slug}/widget.js", summary="嵌入脚本（一行引入）")
async def public_agent_widget(slug: str) -> PlainTextResponse:
    _published_agent_by_slug(slug)
    settings = get_settings()
    # widget 以同源相对路径拼 API —— 部署在反代同域时天然同源；
    # 跨域嵌入时由部署方设置 FRONTEND_BASE_URL 生成绝对地址。
    api_base = (settings.frontend_base_url or "").rstrip("/") if hasattr(settings, "frontend_base_url") else ""
    js = (
        _WIDGET_TEMPLATE
        .replace("__API_BASE__", json.dumps(api_base or ""))
        .replace("__SLUG__", json.dumps(slug))
    )
    return PlainTextResponse(
        js,
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


# ────────────────────────── 评测 ──────────────────────────


def _load_dataset(dataset_id: int, *, current_user: UserModel | None = None) -> EvalDatasetModel:
    """取评测数据集；传入 current_user 时同时校验归属。

    历史坑：这些端点原本只 `get_current_user` 就放行，任何登录用户都能
    删除/篡改他人的评测集与用例。现在普通用户只能操作自己创建的，
    管理员（is_admin_like）可代管。
    """
    with create_db_session() as db:
        row = db.get(EvalDatasetModel, dataset_id)
    if row is None:
        raise HTTPException(status_code=404, detail="dataset not found")
    if current_user is not None:
        if not is_admin_like(current_user.role) and row.created_by != current_user.id:
            raise HTTPException(status_code=404, detail="dataset not found")
    return row


@router.get("/agent/evals/datasets", summary="评测数据集列表")
async def list_eval_datasets(current_user: UserModel = Depends(get_current_user)) -> dict:
    with create_db_session() as db:
        stmt = select(EvalDatasetModel).order_by(EvalDatasetModel.created_at.desc())
        if not is_admin_like(current_user.role):
            stmt = stmt.where(EvalDatasetModel.created_by == current_user.id)
        rows = db.scalars(stmt).all()
        datasets = []
        for row in rows:
            cases = db.scalars(
                select(EvalCaseModel).where(EvalCaseModel.dataset_id == row.id)
            ).all()
            datasets.append({
                "id": row.id,
                "name": row.name,
                "description": row.description,
                "case_count": len(cases),
                "created_at": row.created_at.isoformat() if row.created_at else None,
            })
    return {"items": datasets}


@router.post("/agent/evals/datasets", summary="创建评测数据集")
async def create_eval_dataset(
    payload: dict[str, Any],
    current_user: UserModel = Depends(get_current_user),
) -> dict:
    name = str(payload.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=422, detail="name 必填")
    with create_db_session() as db:
        row = EvalDatasetModel(
            name=name,
            description=str(payload.get("description") or "")[:1000],
            created_by=current_user.id,
        )
        db.add(row)
        db.commit()
        return {"id": row.id, "name": row.name}


@router.delete("/agent/evals/datasets/{dataset_id}", summary="删除评测数据集（级联删除用例）")
async def delete_eval_dataset(dataset_id: int, current_user: UserModel = Depends(get_current_user)) -> dict:
    _load_dataset(dataset_id, current_user=current_user)
    with create_db_session() as db:
        db.execute(delete(EvalCaseModel).where(EvalCaseModel.dataset_id == dataset_id))
        db.execute(delete(EvalRunModel).where(EvalRunModel.dataset_id == dataset_id))
        db.execute(delete(EvalDatasetModel).where(EvalDatasetModel.id == dataset_id))
        db.commit()
    return {"success": True}


@router.get("/agent/evals/datasets/{dataset_id}", summary="数据集详情（含用例）")
async def get_eval_dataset(dataset_id: int, current_user: UserModel = Depends(get_current_user)) -> dict:
    row = _load_dataset(dataset_id, current_user=current_user)
    with create_db_session() as db:
        cases = db.scalars(
            select(EvalCaseModel).where(EvalCaseModel.dataset_id == dataset_id)
        ).all()
    return {
        "id": row.id,
        "name": row.name,
        "description": row.description,
        "cases": [
            {
                "id": c.id,
                "input": c.input,
                "expected": json.loads(c.expected_json or "{}"),
                "note": c.note,
            }
            for c in cases
        ],
    }


@router.post("/agent/evals/datasets/{dataset_id}/cases", summary="添加评测用例")
async def add_eval_case(dataset_id: int, payload: dict[str, Any], current_user: UserModel = Depends(get_current_user)) -> dict:
    _load_dataset(dataset_id, current_user=current_user)
    text = str(payload.get("input") or "").strip()
    if not text:
        raise HTTPException(status_code=422, detail="input 必填")
    expected = payload.get("expected") or {}
    if not isinstance(expected, dict):
        raise HTTPException(status_code=422, detail="expected 必须是对象")
    with create_db_session() as db:
        row = EvalCaseModel(
            dataset_id=dataset_id,
            input=text,
            expected_json=json.dumps(expected, ensure_ascii=False),
            note=str(payload.get("note") or "")[:200] or None,
        )
        db.add(row)
        db.commit()
        return {"id": row.id}


@router.delete("/agent/evals/cases/{case_id}", summary="删除评测用例")
async def delete_eval_case(case_id: int, current_user: UserModel = Depends(get_current_user)) -> dict:
    with create_db_session() as db:
        case = db.get(EvalCaseModel, case_id)
        if case is None:
            raise HTTPException(status_code=404, detail="case not found")
        # 通过所属数据集校验归属，避免任意登录用户删除他人用例
        dataset = db.get(EvalDatasetModel, case.dataset_id)
        if dataset is None or (
            not is_admin_like(current_user.role) and dataset.created_by != current_user.id
        ):
            raise HTTPException(status_code=404, detail="case not found")
        db.delete(case)
        db.commit()
    return {"success": True}


def _keyword_violation(output: str, expected: dict[str, Any]) -> str | None:
    """关键词硬约束：contains 缺失 / not_contains 命中。返回违反说明或 None。"""
    lower = (output or "").lower()
    for keyword in expected.get("contains") or []:
        if str(keyword).lower() not in lower:
            return f"输出缺少关键词: {keyword}"
    for keyword in expected.get("not_contains") or []:
        if str(keyword).lower() in lower:
            return f"输出包含禁止关键词: {keyword}"
    return None


def _score_case(output: str, expected: dict[str, Any]) -> tuple[bool, str | None]:
    """关键词规则评分（mode=keywords 的实现，也是 LLM 评分失败的兜底）。"""
    if not expected:
        return bool((output or "").strip()), None
    violation = _keyword_violation(output, expected)
    if violation:
        return False, violation
    return True, None


async def _judge_case(case_input: str, output: str, expected: dict[str, Any]) -> tuple[bool, str | None, float | None]:
    """按 expected.mode 评分。llm 模式：语义判分 + 关键词硬约束一票否决。"""
    mode = str(expected.get("mode") or "keywords")
    passed, reason = _score_case(output, expected)
    if mode != "llm":
        return passed, reason, None

    from app.services.eval_grader import grade_with_llm

    try:
        verdict = await grade_with_llm(case_input, output, expected)
    except Exception:  # noqa: BLE001 -- 评分器任何故障退关键词结论
        verdict = None
    if verdict is None:
        return passed, reason, None  # 评分器故障：退关键词结论
    hard = _keyword_violation(output, expected) if expected else None
    if hard:
        return False, hard, verdict["score"]
    return bool(verdict["passed"]), verdict["reason"] or reason, verdict["score"]


async def _execute_eval(run_id: int, dataset_id: int, profile_id: int, admin: UserModel) -> None:
    """后台执行评测：逐用例跑一轮完整 agent（工具可用），聚合结果与评分。"""
    from app.core.timezone import app_now
    from app.db.session import create_db_session
    from app.services.agent import get_agent_service

    agent_service = get_agent_service()
    results: list[dict[str, Any]] = []

    def _load():
        with create_db_session() as db:
            dataset = db.get(EvalDatasetModel, dataset_id)
            cases = db.scalars(
                select(EvalCaseModel).where(EvalCaseModel.dataset_id == dataset_id)
            ).all()
            return dataset, list(cases)

    try:
        dataset, cases = await asyncio.to_thread(_load)
        total = len(cases)
        for index, case in enumerate(cases):
            expected = json.loads(case.expected_json or "{}")
            session_id = f"eval-{run_id}-{case.id}"
            request = AgentStreamRequest(
                message=case.input,
                session_id=session_id,
                agent_profile_id=profile_id,
                max_steps=10,
            )
            output_parts: list[str] = []
            tool_calls = 0
            error: str | None = None
            started = asyncio.get_event_loop().time()
            try:
                async for event in agent_service.stream_chat(request, admin):
                    et = event.get("event")
                    if et == "delta":
                        output_parts.append(str(event.get("data", {}).get("content") or ""))
                    elif et == "tool_calls":
                        tool_calls += len(event.get("data", {}).get("tool_calls") or [])
                    elif et == "error":
                        error = str(event.get("data", {}).get("message") or "error")
                        break
                    elif et == "done":
                        break
            except Exception as exc:  # noqa: BLE001
                error = repr(exc)[:300]
            output = "".join(output_parts)
            duration_ms = int((asyncio.get_event_loop().time() - started) * 1000)
            passed, reason, score = await _judge_case(case.input, output, expected)
            if error:
                passed = False
                reason = f"运行出错: {error}"
                score = None
            results.append({
                "case_id": case.id,
                "input": case.input[:400],
                "output": output[:2000],
                "passed": passed,
                "reason": reason,
                "score": score,
                "error": error,
                "duration_ms": duration_ms,
                "tool_calls": tool_calls,
            })
            passed_count = sum(1 for r in results if r["passed"])
            with create_db_session() as db:
                run = db.get(EvalRunModel, run_id)
                run.total = total
                run.passed = passed_count
                run.results_json = json.dumps(results, ensure_ascii=False)
                db.commit()

        with create_db_session() as db:
            run = db.get(EvalRunModel, run_id)
            run.status = "done"
            run.total = len(cases)
            run.passed = sum(1 for r in results if r["passed"])
            run.results_json = json.dumps(results, ensure_ascii=False)
            run.finished_at = app_now()
            db.commit()
    except Exception as exc:  # noqa: BLE001
        _logger.exception("eval run failed")
        with create_db_session() as db:
            run = db.get(EvalRunModel, run_id)
            if run is not None:
                run.status = "error"
                run.error = repr(exc)[:500]
                run.finished_at = app_now()
                db.commit()


@router.post("/agent/evals/datasets/{dataset_id}/run", summary="对指定智能体执行评测")
async def start_eval_run(
    dataset_id: int,
    payload: dict[str, Any],
    current_user: UserModel = Depends(require_perm("audit:metrics")),
) -> dict:
    # 评测执行是质量指标操作：走权限点 audit:metrics，前后端口径一致。
    _load_dataset(dataset_id, current_user=current_user)
    profile_id = int(payload.get("profile_id") or 0)
    with create_db_session() as db:
        if db.get(AgentProfileModel, profile_id) is None:
            raise HTTPException(status_code=404, detail="agent profile not found")
        run = EvalRunModel(
            dataset_id=dataset_id,
            profile_id=profile_id,
            status="running",
            created_by=current_user.id,
        )
        db.add(run)
        db.commit()
        run_id = run.id

    asyncio.create_task(
        _execute_eval(run_id, dataset_id, profile_id, current_user)
    )
    return {"run_id": run_id, "status": "running"}


@router.get("/agent/evals/runs", summary="评测运行列表")
async def list_eval_runs(
    dataset_id: int | None = Query(default=None),
    limit: int = Query(default=30, ge=1, le=100),
    current_user: UserModel = Depends(get_current_user),
) -> dict:
    # 评测运行列表：用权限点判定，不再硬编码角色（最小权限 + 矩阵一致）
    with create_db_session() as db:
        if not has_permission(db, current_user, "audit:metrics"):
            raise HTTPException(status_code=403, detail="缺少权限：audit:metrics")
        stmt = select(EvalRunModel).order_by(EvalRunModel.created_at.desc()).limit(limit)
        if dataset_id:
            stmt = stmt.where(EvalRunModel.dataset_id == dataset_id)
        rows = db.scalars(stmt).all()
    return {
        "items": [
            {
                "id": r.id,
                "dataset_id": r.dataset_id,
                "profile_id": r.profile_id,
                "status": r.status,
                "total": r.total,
                "passed": r.passed,
                "error": r.error,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "finished_at": r.finished_at.isoformat() if r.finished_at else None,
            }
            for r in rows
        ]
    }


@router.get("/agent/evals/runs/{run_id}", summary="评测运行详情（含每用例结果）")
async def get_eval_run(run_id: int, current_user: UserModel = Depends(get_current_user)) -> dict:
    with create_db_session() as db:
        if not has_permission(db, current_user, "audit:metrics"):
            raise HTTPException(status_code=403, detail="缺少权限：audit:metrics")
        run = db.get(EvalRunModel, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    return {
        "id": run.id,
        "dataset_id": run.dataset_id,
        "profile_id": run.profile_id,
        "status": run.status,
        "total": run.total,
        "passed": run.passed,
        "results": json.loads(run.results_json or "[]"),
        "error": run.error,
        "created_at": run.created_at.isoformat() if run.created_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
    }
