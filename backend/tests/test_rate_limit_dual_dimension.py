"""回归：登录限流必须是双维度（email + IP），不能绑成一个 key（P1-5）。

背景：旧实现把 email 与 IP 拼成**一个** key ``{scope}:{email}:{ip}``：
- 同一 email 从 N 个 IP 爆破 → 每个 IP 各算一个 key，**限流失效**
- 同一 IP 撞 N 个 email → 每个 email 各算一个 key，**撞库不被拦**

两种都是真实攻击形态，旧 key 同时漏掉两边。
现在拆成 email 维度 + IP 维度，任一超限即拒。
"""
from __future__ import annotations

import pytest

from app.core.config import get_settings
from app.services import rate_limiter


@pytest.fixture(autouse=True)
def _clean():
    """每个用例前后清空相关维度，避免跨用例污染。"""
    settings = get_settings()
    for scope in ("login", "register"):
        for email in ("victim@example.com", "other@example.com", ""):
            for ip in ("1.1.1.1", "2.2.2.2", "testclient"):
                rate_limiter.clear_rate_limit(
                    settings, scope, email=email or None, client_ip=ip
                )
    yield
    for scope in ("login", "register"):
        for email in ("victim@example.com", "other@example.com", ""):
            for ip in ("1.1.1.1", "2.2.2.2", "testclient"):
                rate_limiter.clear_rate_limit(
                    settings, scope, email=email or None, client_ip=ip
                )


def test_keys_are_dual_dimension():
    """key 必须拆成 email 维度与 IP 维度两个独立 key。"""
    keys = rate_limiter._dimension_keys(
        "login", email="Victim@Example.com", client_ip="1.1.1.1"
    )
    count_keys = [k[0] for k in keys]
    assert len(count_keys) == 2, f"应有 email + IP 两个维度，实际 {count_keys}"
    assert any(":email:" in k for k in count_keys)
    assert any(":ip:" in k for k in count_keys)


def test_no_email_still_has_ip_dimension():
    """没带 email（注册/重置密码）时仍有 IP 维度，不能完全无限流。"""
    keys = rate_limiter._dimension_keys("register", client_ip="1.1.1.1")
    assert len(keys) == 1
    assert ":ip:" in keys[0][0]


def test_same_email_many_ips_blocked_by_email_dimension():
    """同一 email 从不同 IP 爆破 —— email 维度必须拦住。"""
    settings = get_settings()
    limit = settings.auth_rate_limit_max_attempts
    for i in range(limit):
        rate_limiter.record_failed_attempt(
            settings, "login", email="victim@example.com", client_ip=f"10.0.0.{i}"
        )
    remaining = rate_limiter.check_rate_limit(
        settings, "login", email="victim@example.com", client_ip="192.168.1.1"
    )
    assert remaining > 0, "同一 email 换 IP 也应被封（email 维度）"


def test_same_ip_many_emails_blocked_by_ip_dimension():
    """同一 IP 撞不同 email —— IP 维度必须拦住。"""
    settings = get_settings()
    limit = settings.auth_rate_limit_max_attempts
    for i in range(limit):
        rate_limiter.record_failed_attempt(
            settings, "login", email=f"user{i}@example.com", client_ip="2.2.2.2"
        )
    remaining = rate_limiter.check_rate_limit(
        settings, "login", email="brand-new@example.com", client_ip="2.2.2.2"
    )
    assert remaining > 0, "同一 IP 换 email 也应被封（IP 维度）"


def test_different_email_and_ip_not_blocked():
    """完全不同的 email + IP 不受影响（不误伤）。"""
    settings = get_settings()
    limit = settings.auth_rate_limit_max_attempts
    for i in range(limit):
        rate_limiter.record_failed_attempt(
            settings, "login", email="victim@example.com", client_ip="1.1.1.1"
        )
    remaining = rate_limiter.check_rate_limit(
        settings, "login", email="other@example.com", client_ip="9.9.9.9"
    )
    assert remaining == 0, "无关的 email+IP 被误封"


def test_clear_removes_all_dimensions():
    """成功登录后必须清掉**两个**维度，否则下次输错一次就被封。"""
    settings = get_settings()
    limit = settings.auth_rate_limit_max_attempts
    for i in range(limit):
        rate_limiter.record_failed_attempt(
            settings, "login", email="victim@example.com", client_ip="1.1.1.1"
        )
    assert rate_limiter.check_rate_limit(
        settings, "login", email="victim@example.com", client_ip="1.1.1.1"
    ) > 0

    rate_limiter.clear_rate_limit(
        settings, "login", email="victim@example.com", client_ip="1.1.1.1"
    )
    assert rate_limiter.check_rate_limit(
        settings, "login", email="victim@example.com", client_ip="1.1.1.1"
    ) == 0, "清除后不该仍被封"
