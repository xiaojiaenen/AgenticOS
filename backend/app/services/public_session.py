"""公开聊天页的会话与配额边界。

背景（P0 缺陷，2026-12-04 修复）：
``POST /api/v1/public/agents/{slug}/chat`` 是**无需登录**的公开入口，但它
此前把 ``user=None`` 直接传给 ``stream_chat``，于是：

1. ``session_id`` 由客户端任意指定 → 载入他人会话全量历史、回传 metadata
   （含 user_email/user_name）、把消息写进受害者会话；
2. ``check_daily_quota`` 因 ``user is None`` 被跳过 → 匿名无限刷上游额度；
3. ``max_steps`` 由调用者控制 → 可设极大值放大成本。

本模块负责把这三条堵上：
- ``issue_session_token``：服务端签发匿名会话 token（独立密钥 + ``typ`` 声明），
  客户端只能带它换回自己那条会话；
- ``resolve_session_from_token``：校验 token 与 slug / 归属；
- ``check_public_quota``：把用量归属到**发布者**（``profile.owner_id``）。

**决策（2026-12-04）：不做速率限流**。公开页不设 per-IP 频控；唯一的用量闸
是发布者的每日 token 配额。访问码比较用 ``secrets.compare_digest``（常量时间）。
"""

from __future__ import annotations

import logging
import secrets
import time
from typing import Any

from app.core.config import get_settings

logger = logging.getLogger("agenticos.public_session")

#: 匿名会话 token 的有效期（7 天）。客户端存 sessionStorage，
#: 刷新页面能恢复历史；过期后服务端拒绝，客户端静默新建。
SESSION_TTL_SECONDS = 7 * 86400

#: token 类型标记。带 typ 的 token 在 ``deps.get_current_user`` 里一律被拒
#: （它不是登录态），只能用于它被签发的那条链路。
TOKEN_TYP = "public_session"


def _secret() -> str:
    """公开会话 token 的签名密钥。

    生产环境必须独立配置 ``PUBLIC_SESSION_SECRET``；缺失时回退到
    ``auth_secret_key`` 并在日志里告警 —— 回退是可用性妥协，不是推荐做法：
    与登录令牌共用一个密钥意味着任一方泄露会同时波及两处。
    """
    settings = get_settings()
    dedicated = (getattr(settings, "public_session_secret", "") or "").strip()
    if dedicated:
        return dedicated
    logger.warning(
        "PUBLIC_SESSION_SECRET 未配置，公开会话 token 回退使用 AUTH_SECRET_KEY；"
        "生产环境应配置独立密钥（见 docs/design/2026-12-04-全量优化方案.md §6.5.2）"
    )
    return settings.auth_secret_key


def issue_session_token(slug: str, session_id: str) -> str:
    """签发匿名会话 token：绑定 slug + 会话 id。"""
    from app.core.security import create_access_token

    # typ 通过 token_typ 参数写入（统一形式，见 §8.6）：
    # 五个签发点都用同一个参数声明令牌用途，避免"有的塞 payload、有的传参数"
    # 两种写法并存导致校验端漏查。
    payload = {
        "slug": slug,
        "sid": session_id,
        "iat": int(time.time()),
    }
    return create_access_token(
        payload,
        secret=_secret(),
        expires_in_seconds=SESSION_TTL_SECONDS,
        token_typ=TOKEN_TYP,
    )


def resolve_session_from_token(token: str, slug: str) -> str | None:
    """校验 token 并返回其绑定的 session_id；不合法返回 None。

    校验项：签名有效、未过期、``typ`` 匹配、``slug`` 匹配。
    """
    from app.core.security import decode_access_token

    if not token:
        return None
    payload = decode_access_token(token, secret=_secret())
    if payload is None:
        return None
    if payload.get("typ") != TOKEN_TYP:
        return None
    if str(payload.get("slug") or "") != slug:
        return None
    sid = payload.get("sid")
    return str(sid) if sid else None


def access_code_matches(provided: Any, expected: Any) -> bool:
    """常量时间比较访问码，避免时序侧信道。

    两边都为空视为"不需要访问码"→ 通过。
    """
    expected_str = str(expected or "")
    if not expected_str:
        return True
    provided_str = str(provided or "")
    return secrets.compare_digest(provided_str, expected_str)


def _app_tokens_today(profile_id: int) -> int:
    """某个公开应用今日消耗的 token（按 profile_id 精确统计，不混其他应用）。"""
    from sqlalchemy import func, select

    from app.core.timezone import app_now
    from app.db.models import AgentUsageEventModel
    from app.db.session import create_db_session

    today = app_now().date()
    with create_db_session() as db:
        total = db.scalar(
            select(func.coalesce(func.sum(
                func.coalesce(AgentUsageEventModel.input_tokens, 0)
                + func.coalesce(AgentUsageEventModel.output_tokens, 0)
            ), 0)).where(
                AgentUsageEventModel.agent_profile_id == profile_id,
                func.date(AgentUsageEventModel.created_at) == today,
            )
        )
    return int(total or 0)


def check_public_quota(
    owner_id: int | None,
    *,
    profile_id: int | None = None,
    app_daily_quota: int = 0,
) -> None:
    """公开聊天页的用量闸：配额归属**发布者**。

    - 发布者存在且启用配额 → 超限抛 ``DailyQuotaExceeded``（端点转成 SSE error）；
    - 发布者为空（平台内置智能体）→ 没有归属对象，放行但记日志。
      这类智能体由管理员维护，其用量本就是平台成本。

    ``app_daily_quota``：发布者在发布配置里填的**应用级**每日 token 上限。
    它与发布者的用户级额度**各自独立生效**（任一超限即拒）：发布者可以
    主动给自己的公开应用设一个更保守的上限，且不能突破平台给他的用户级额度。
    应用级统计按 ``agent_profile_id`` 精确隔离 —— 同一发布者的多个公开应用
    不会互相挤占额度。

    注意：这不是限流（决策 4 明确不做速率限制），只拦"当日额度已用尽"。
    """
    if owner_id is None and not (profile_id and app_daily_quota > 0):
        logger.info("public chat: profile has no owner, quota not attributed")
        return

    if owner_id is not None:
        from app.services.quota_service import check_daily_quota

        check_daily_quota(owner_id, role="user")

    # 应用级上限：按 profile 精确统计该公开应用今日 token。
    if app_daily_quota and app_daily_quota > 0:
        if profile_id is None:
            logger.warning("public chat: app_daily_quota set but profile_id missing; skipping app quota")
        else:
            from app.services.quota_service import DailyQuotaExceeded

            used = _app_tokens_today(profile_id)
            if used >= app_daily_quota:
                raise DailyQuotaExceeded(used, app_daily_quota)


def cap_max_steps(requested: Any, *, profile_max_steps: int | None) -> int | None:
    """把客户端请求的 max_steps 收敛到 profile / 全局上限之内。

    ``requested`` 可能是 None / 非数字 / 极大值 —— 一律收敛，不接受客户端
    直接把步数上限抬到 99999。
    """
    settings = get_settings()
    ceiling = int(profile_max_steps or getattr(settings, "agent_max_steps", 30) or 30)
    try:
        value = int(requested) if requested is not None else 0
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    return min(value, ceiling)
