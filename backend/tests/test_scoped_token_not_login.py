"""回归：用途受限的令牌不得当作平台登录态使用。

背景（安全缺陷，2026-12-04 修复）：
``get_current_user`` 只看 ``sub`` 就取用户，``website_private`` 站点分享
令牌带 ``sub=<部署者 user_id>`` 但**不带 sid**，于是会话吊销检查被整段跳过，
直接以部署者身份放行全站 API —— 任何拿到私密站点分享链接的人都等于拿到了
站点所有者的全站凭证。

``app_platform`` 侧对同一令牌有显式 ``scope`` 拦截，``deps`` 侧没有，
这是典型的"两处各写一遍判定、其中一处漏了"。

契约：**任何带 scope 的令牌都不是登录态**（scope 是"用途受限的访问凭证"
的标记）。新增令牌类型时只要带 scope 就自动被拒，不会再重演。
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.security import create_access_token, hash_password
from app.db.models import UserModel
from app.db.session import create_db_session
from app.main import app as fastapi_app


@pytest.fixture()
def client():
    return TestClient(fastapi_app)


@pytest.fixture()
def plain_user():
    suffix = uuid4().hex[:8]
    email = f"scope-token-{suffix}@test.local"
    with create_db_session() as db:
        user = UserModel(
            email=email,
            name="scope 测试用户",
            password_hash=hash_password("password-123"),
            role="user",
            is_active=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        uid = int(user.id)
    try:
        yield uid
    finally:
        from sqlalchemy import delete

        with create_db_session() as db:
            db.execute(delete(UserModel).where(UserModel.id == uid))
            db.commit()


def _mint(payload: dict) -> str:
    return create_access_token(
        payload,
        secret=get_settings().auth_secret_key,
        expires_in_seconds=3600,
    )


def test_website_private_token_rejected_as_login(client, plain_user):
    """私密站点分享令牌 → /auth/me 必须 401（而不是以部署者身份放行）。"""
    token = _mint({"sub": str(plain_user), "scope": "website_private", "slug": "demo"})
    resp = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401, resp.text


def test_website_preview_token_rejected_as_login(client, plain_user):
    """站点预览令牌（带 sid）同样不得当登录态 —— scope 一律拒绝。"""
    token = _mint(
        {"sub": str(plain_user), "scope": "website_preview", "sid": "s1", "slug": "demo"}
    )
    resp = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401, resp.text


def test_plain_login_token_still_works(client, plain_user):
    """对照组：不带 scope 的普通登录令牌不受影响。"""
    token = _mint({"sub": str(plain_user), "email": "x@test.local", "role": "user"})
    resp = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["id"] == plain_user
