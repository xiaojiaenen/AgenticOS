"""回归：网站用 **AgenticOS 平台账号**登录（auth.mode = platform）。

用户诉求：「我想要的是用 AgenticOS 的登录注册」——网站与平台同源，
直接复用平台登录态换取应用令牌，而不是每个应用各维护一套账号。
"""

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.security import create_access_token, hash_password
from app.db.models import AppMembershipModel, AppModel, AppUserModel, UserModel
from app.db.session import create_db_session
from app.main import app as fastapi_app

PLATFORM_MANIFEST = {
    "version": 1,
    "name": "旅行计划",
    "auth": {
        "mode": "platform",
        "loginMethods": ["email"],
        "roles": ["viewer", "editor"],
    },
    "models": [
        {
            "name": "travel_plan",
            "fields": [{"name": "title", "type": "string", "required": True}],
            "permissions": {"read": ["*"], "create": ["owner"]},
        }
    ],
}


@pytest.fixture()
def client():
    return TestClient(fastapi_app)


def _make_user(email: str) -> tuple[int, str]:
    with create_db_session() as db:
        user = UserModel(
            email=email, name="平台用户",
            password_hash=hash_password("password-123"),
            role="user", is_active=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        uid = user.id
    from app.core.config import get_settings

    token = create_access_token(
        {"sub": str(uid), "email": email, "role": "user"},
        secret=get_settings().auth_secret_key,
        expires_in_seconds=3600,
    )
    return uid, token


def _make_app(slug: str, *, mode: str = "platform") -> str:
    manifest = dict(PLATFORM_MANIFEST)
    manifest["auth"] = dict(PLATFORM_MANIFEST["auth"], mode=mode)
    with create_db_session() as db:
        db.add(AppModel(
            id=str(uuid4()), name="旅行计划", slug=slug, status="deployed",
            manifest_json=__import__("json").dumps(manifest, ensure_ascii=False),
        ))
        db.commit()
    return slug


def _cleanup(slug: str, email: str) -> None:
    with create_db_session() as db:
        app_row = db.query(AppModel).filter(AppModel.slug == slug).first()
        if app_row is not None:
            user_ids = [u.id for u in db.query(AppUserModel).filter(AppUserModel.app_id == app_row.id).all()]
            if user_ids:
                db.query(AppMembershipModel).filter(AppMembershipModel.app_user_id.in_(user_ids)).delete(synchronize_session=False)
            db.query(AppUserModel).filter(AppUserModel.app_id == app_row.id).delete(synchronize_session=False)
            db.query(AppModel).filter(AppModel.id == app_row.id).delete(synchronize_session=False)
        db.query(UserModel).filter(UserModel.email == email).delete(synchronize_session=False)
        db.commit()


def test_platform_login_maps_platform_user(client):
    suffix = uuid4().hex[:8]
    email = f"plat-{suffix}@test.local"
    slug = f"app-plat-{suffix}"
    uid, token = _make_user(email)
    _make_app(slug)

    try:
        resp = client.post(
            f"/api/v1/apps/{slug}/auth/platform",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["access_token"]
        assert body["created"] is True
        assert body["user"]["email"] == email
        # 默认角色按 manifest roles 取 viewer
        assert body["user"]["roles"] == ["viewer"]

        with create_db_session() as db:
            row = db.query(AppUserModel).filter(
                AppUserModel.app_id == (
                    db.query(AppModel).filter(AppModel.slug == slug).one().id
                )
            ).one()
            assert row.platform_user_id == uid

        # 第二次登录复用同一条应用账号
        resp2 = client.post(
            f"/api/v1/apps/{slug}/auth/platform",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp2.status_code == 200
        assert resp2.json()["created"] is False
        with create_db_session() as db:
            app_row = db.query(AppModel).filter(AppModel.slug == slug).one()
            count = db.query(AppUserModel).filter(AppUserModel.app_id == app_row.id).count()
            assert count == 1
    finally:
        _cleanup(slug, email)


def test_platform_login_requires_platform_token(client):
    suffix = uuid4().hex[:8]
    slug = f"app-plat2-{suffix}"
    _make_app(slug)
    try:
        resp = client.post(f"/api/v1/apps/{slug}/auth/platform")
        assert resp.status_code == 401
        assert "登录" in resp.json()["detail"]
    finally:
        _cleanup(slug, f"nobody-{suffix}@test.local")


def test_platform_login_rejected_when_mode_not_platform(client):
    suffix = uuid4().hex[:8]
    email = f"plat3-{suffix}@test.local"
    slug = f"app-plat3-{suffix}"
    _, token = _make_user(email)
    _make_app(slug, mode="none")
    try:
        resp = client.post(
            f"/api/v1/apps/{slug}/auth/platform",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 403
        assert "platform" in resp.json()["detail"]
    finally:
        _cleanup(slug, email)


def test_website_private_token_cannot_be_used_as_login(client):
    suffix = uuid4().hex[:8]
    slug = f"app-plat4-{suffix}"
    _make_app(slug)
    from app.core.config import get_settings

    site_token = create_access_token(
        {"sub": "1", "scope": "website_private", "slug": "x"},
        secret=get_settings().auth_secret_key,
        expires_in_seconds=3600,
    )
    try:
        resp = client.post(
            f"/api/v1/apps/{slug}/auth/platform",
            headers={"Authorization": f"Bearer {site_token}"},
        )
        assert resp.status_code == 401
    finally:
        _cleanup(slug, f"nobody2-{suffix}@test.local")
