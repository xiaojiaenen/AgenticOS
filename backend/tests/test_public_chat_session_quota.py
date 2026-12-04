"""回归：公开聊天页（/app/{slug}）的会话 token 与配额归属。

背景（P0 缺陷，2026-12-04 修复）：
``POST /api/v1/public/agents/{slug}/chat`` 无需登录，此前把 ``user=None``
直接传给 ``stream_chat``，带来三条独立危害：

1. **跨用户数据泄漏**：客户端可指定任意 ``session_id`` → 载入他人会话全量
   历史（可诱导模型复述）、``session`` 事件回传 metadata（含 user_email）、
   并把消息写进受害者会话；
2. **无上限花费**：``check_daily_quota`` 因 ``user is None`` 被跳过，用量记到
   ``user_id=None`` 不归属任何人；
3. **步数放大**：``max_steps`` 由调用者控制，可设 99999。

修复：服务端签发匿名会话 token（绑定 slug + typ 声明），配额归属**发布者**，
max_steps 收敛到 profile/全局上限。

决策（2026-12-04）：**不做速率限流** —— 唯一的用量闸是发布者每日 token 配额。

（注：鉴权边界/访问码/404 语义的既有覆盖在 test_public_agent_boundary.py。）
"""

from __future__ import annotations

import pytest

from app.services.public_session import (
    TOKEN_TYP,
    access_code_matches,
    cap_max_steps,
    issue_session_token,
    resolve_session_from_token,
)


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient

    from app.main import app

    return TestClient(app)


# ── 会话 token ────────────────────────────────────────────────────────────


def test_token_roundtrip():
    token = issue_session_token("demo-slug", "sess-abc")
    assert resolve_session_from_token(token, "demo-slug") == "sess-abc"


def test_token_rejected_for_other_slug():
    """token 绑定 slug：换个 slug 用同一个 token 无效（防止跨应用复用）。"""
    token = issue_session_token("slug-a", "sess-1")
    assert resolve_session_from_token(token, "slug-b") is None


def test_token_rejected_for_garbage():
    assert resolve_session_from_token("", "slug") is None
    assert resolve_session_from_token("not-a-jwt", "slug") is None


def test_token_carries_typ_declaration():
    """必须带 typ 声明 —— deps.get_current_user 据此识别它不是登录态。"""
    from app.core.security import decode_access_token
    from app.services.public_session import _secret

    token = issue_session_token("slug", "sid-1")
    payload = decode_access_token(token, secret=_secret())
    assert payload is not None
    assert payload.get("typ") == TOKEN_TYP == "public_session"


def test_public_session_token_cannot_be_used_as_login(client):
    """公开会话 token 不是登录态：拿去调 /auth/me 必须 401。"""
    token = issue_session_token("slug", "sid-1")
    resp = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401


# ── 访问码 ────────────────────────────────────────────────────────────────


def test_access_code_absent_means_open():
    assert access_code_matches("anything", "") is True
    assert access_code_matches(None, None) is True


def test_access_code_compare():
    assert access_code_matches("secret", "secret") is True
    assert access_code_matches("Secret", "secret") is False
    assert access_code_matches(None, "secret") is False


# ── max_steps 收敛 ────────────────────────────────────────────────────────


def test_max_steps_none_stays_none():
    assert cap_max_steps(None, profile_max_steps=None) is None


def test_max_steps_capped_by_global():
    """客户端传 99999 必须被压到全局上限。"""
    from app.core.config import get_settings

    ceiling = int(get_settings().agent_max_steps)
    assert cap_max_steps(99999, profile_max_steps=None) == ceiling


def test_max_steps_capped_by_profile():
    assert cap_max_steps(50, profile_max_steps=8) == 8


def test_max_steps_below_ceiling_kept():
    assert cap_max_steps(5, profile_max_steps=10) == 5


def test_max_steps_junk_ignored():
    assert cap_max_steps("abc", profile_max_steps=10) is None
    assert cap_max_steps(-1, profile_max_steps=10) is None


# ── 编排层硬边界 ──────────────────────────────────────────────────────────


def test_stream_chat_rejects_anonymous_session_id():
    """匿名调用（user=None）带 session_id → 直接拒绝。

    编排层兜底：即便某个端点忘了校验，也不会把他人会话历史载入 agent。
    """
    import asyncio

    from app.schemas.agent import AgentStreamRequest
    from app.services.agent.service import AgentService

    service = AgentService.__new__(AgentService)  # 只验证入口守卫，不构造依赖
    # published_slug 标记这是公开入口（匿名面）
    request = AgentStreamRequest(
        message="hi", session_id="someone-elses-session", published_slug="demo"
    )

    async def _run():
        async for _ in service.stream_chat(request, None):
            pass

    with pytest.raises(PermissionError, match="session_id"):
        asyncio.run(_run())


# ── 配额归属 ──────────────────────────────────────────────────────────────


def test_quota_attributed_to_owner(monkeypatch):
    """配额检查必须作用在**发布者**身上，而不是被跳过。"""
    from app.services import quota_service
    from app.services.public_session import check_public_quota

    calls: list[int] = []

    def _fake_check(user_id: int, *, role: str = "user"):
        calls.append(user_id)
        return {"quota": 100, "used": 0}

    monkeypatch.setattr(quota_service, "check_daily_quota", _fake_check)
    check_public_quota(42)
    assert calls == [42]


def test_quota_skipped_when_profile_has_no_owner(monkeypatch):
    """平台内置智能体（owner_id 为空）没有归属对象：放行但记日志。"""
    from app.services import quota_service
    from app.services.public_session import check_public_quota

    calls: list[int] = []
    monkeypatch.setattr(
        quota_service, "check_daily_quota",
        lambda user_id, *, role="user": calls.append(user_id),
    )

    check_public_quota(None)
    assert calls == []


def test_quota_exceeded_propagates(monkeypatch):
    """超限必须抛出来（端点据此返回 429，而不是静默继续烧额度）。"""
    from app.services import quota_service
    from app.services.public_session import check_public_quota
    from app.services.quota_service import DailyQuotaExceeded

    def _boom(user_id: int, *, role: str = "user"):
        raise DailyQuotaExceeded(used=1000, quota=1000)

    monkeypatch.setattr(quota_service, "check_daily_quota", _boom)

    with pytest.raises(DailyQuotaExceeded):
        check_public_quota(7)


def test_app_level_quota_enforced(monkeypatch):
    """应用级每日配额必须按 profile 精确统计并拦截。

    Owner 的用户级额度很高（不拦），但应用自己设了很低的上限 → 超限拒绝。
    """
    import app.services.public_session as ps

    monkeypatch.setattr(
        "app.services.quota_service.check_daily_quota",
        lambda user_id, *, role="user": {"quota": 999999, "used": 0},
    )
    monkeypatch.setattr(ps, "_app_tokens_today", lambda profile_id: 5000)

    from app.services.quota_service import DailyQuotaExceeded

    with pytest.raises(DailyQuotaExceeded):
        ps.check_public_quota(42, profile_id=7, app_daily_quota=1000)


def test_app_level_quota_allows_below_limit(monkeypatch):
    import app.services.public_session as ps

    monkeypatch.setattr(
        "app.services.quota_service.check_daily_quota",
        lambda user_id, *, role="user": {"quota": 999999, "used": 0},
    )
    monkeypatch.setattr(ps, "_app_tokens_today", lambda profile_id: 500)

    # 不抛异常即可
    ps.check_public_quota(42, profile_id=7, app_daily_quota=1000)


# ── RuntimeAgentProfile 携带 owner_id ─────────────────────────────────────


def test_runtime_profile_exposes_owner_id():
    """公开端点靠 runtime_profile.owner_id 做配额归属，字段必须存在。"""
    from app.services.agent_profile_service import RuntimeAgentProfile

    assert "owner_id" in RuntimeAgentProfile.__dataclass_fields__
