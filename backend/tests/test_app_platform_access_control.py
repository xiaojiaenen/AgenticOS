"""回归：应用访问控制（谁能进 / 谁不能进）+ 审计留痕。

需求：
- 只允许 AgenticOS 平台账号；
- 应用可切换「所有平台用户」/「白名单」；
- 白名单移除**立即生效**（不依赖令牌过期）；
- 登录被拒、数据访问被拒都要有审计。
"""

import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.security import create_access_token, hash_password
from app.db.models import (
    AppAccessModel,
    AppMembershipModel,
    AppModel,
    AppUserModel,
    AuditLogModel,
    UserModel,
)
from app.db.session import create_db_session
from app.main import app as fastapi_app

MANIFEST = {
    "version": 1,
    "name": "学习打卡",
    "auth": {"mode": "platform", "roles": ["viewer"]},
    "models": [
        {
            "name": "notes",
            "fields": [{"name": "text", "type": "string", "required": True}],
            "permissions": {"read": ["*"], "create": ["*"]},
        }
    ],
}


@pytest.fixture()
def client():
    return TestClient(fastapi_app)


def _platform_user(email: str, role: str = "user") -> tuple[int, str]:
    with create_db_session() as db:
        user = UserModel(
            email=email, name=email.split("@")[0],
            password_hash=hash_password("password-123"),
            role=role, is_active=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        uid = user.id
    token = create_access_token(
        {"sub": str(uid), "email": email, "role": role},
        secret=get_settings().auth_secret_key,
        expires_in_seconds=3600,
    )
    return uid, token


def _deployed_app(slug: str, email: str) -> str:
    with create_db_session() as db:
        owner = db.query(UserModel).filter(UserModel.email == email).one()
        app = AppModel(
            id=str(uuid4()), name="学习打卡", slug=slug, status="deployed",
            owner_user_id=owner.id, access_mode="all",
            manifest_json=json.dumps(MANIFEST, ensure_ascii=False),
        )
        db.add(app)
        db.commit()
        return app.id


def _cleanup(slug: str, *emails: str) -> None:
    with create_db_session() as db:
        app = db.query(AppModel).filter(AppModel.slug == slug).first()
        if app is not None:
            ids = [u.id for u in db.query(AppUserModel).filter(AppUserModel.app_id == app.id).all()]
            if ids:
                db.query(AppMembershipModel).filter(AppMembershipModel.app_user_id.in_(ids)).delete(synchronize_session=False)
            db.query(AppAccessModel).filter(AppAccessModel.app_id == app.id).delete(synchronize_session=False)
            db.query(AppUserModel).filter(AppUserModel.app_id == app.id).delete(synchronize_session=False)
            db.delete(app)
        for email in emails:
            db.query(AuditLogModel).filter(AuditLogModel.actor_email == email).delete(synchronize_session=False)
            db.query(UserModel).filter(UserModel.email == email).delete(synchronize_session=False)
        db.commit()


def test_allowlist_blocks_and_revokes_immediately(client):
    suffix = uuid4().hex[:8]
    slug = f"acc-{suffix}"
    admin_email = f"accadm-{suffix}@test.local"
    email1 = f"stu1-{suffix}@test.local"
    email2 = f"stu2-{suffix}@test.local"
    _, admin_token = _platform_user(admin_email, "admin")
    uid1, token1 = _platform_user(email1)
    _, token2 = _platform_user(email2)
    app_id = _deployed_app(slug, admin_email)

    try:
        # 1) 切白名单，只放 uid1
        put = client.put(
            f"/api/v1/admin/apps/{app_id}/access",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"mode": "allowlist", "user_ids": [uid1]},
        )
        assert put.status_code == 200, put.text
        assert put.json()["mode"] == "allowlist"
        assert [u["id"] for u in put.json()["users"]] == [uid1]

        # 2) 名单内可换令牌；名单外 403
        ok = client.post(
            f"/api/v1/apps/{app_id}/auth/platform",
            headers={"Authorization": f"Bearer {token1}"},
        )
        assert ok.status_code == 200, ok.text
        app_token = ok.json()["access_token"]
        blocked = client.post(
            f"/api/v1/apps/{app_id}/auth/platform",
            headers={"Authorization": f"Bearer {token2}"},
        )
        assert blocked.status_code == 403
        assert "指定成员" in blocked.json()["detail"]

        # 3) 已有应用令牌读数据正常
        headers = {"Authorization": f"Bearer {app_token}"}
        assert client.get(f"/api/v1/apps/{app_id}/data/notes", headers=headers).status_code == 200

        # 4) 移出名单 → **同一个旧令牌**立即 403（实时查，不等过期）
        clear = client.put(
            f"/api/v1/admin/apps/{app_id}/access",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"mode": "allowlist", "user_ids": []},
        )
        assert clear.status_code == 200
        revoked = client.get(f"/api/v1/apps/{app_id}/data/notes", headers=headers)
        assert revoked.status_code == 403, revoked.text
        assert "指定成员" in revoked.json()["detail"]

        # 5) 审计：访问策略变更 + 登录拒绝 + 数据读取拒绝 都有留痕
        with create_db_session() as db:
            by_action: dict[str, set[str]] = {}
            for row in db.query(AuditLogModel).filter(AuditLogModel.resource_id == str(app_id)).all():
                by_action.setdefault(row.action, set()).add(row.result)
            assert "allow" in by_action.get("app_platform.access.update", set())
            assert "deny" in by_action.get("app_platform.auth.platform_login", set())
            assert "deny" in by_action.get("app_platform.data.list", set())
    finally:
        _cleanup(slug, admin_email, email1, email2)


def test_allowlist_rejects_unknown_user_id(client):
    suffix = uuid4().hex[:8]
    slug = f"acc2-{suffix}"
    admin_email = f"accadm2-{suffix}@test.local"
    _, admin_token = _platform_user(admin_email, "admin")
    app_id = _deployed_app(slug, admin_email)
    try:
        resp = client.put(
            f"/api/v1/admin/apps/{app_id}/access",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"mode": "allowlist", "user_ids": [99999999]},
        )
        assert resp.status_code == 400
        assert "用户不存在" in resp.json()["detail"]
    finally:
        _cleanup(slug, admin_email)


def test_all_mode_allows_any_platform_user(client):
    suffix = uuid4().hex[:8]
    slug = f"acc3-{suffix}"
    admin_email = f"accadm3-{suffix}@test.local"
    email = f"anyone-{suffix}@test.local"
    _, _admin_token = _platform_user(admin_email, "admin")
    _, token = _platform_user(email)
    app_id = _deployed_app(slug, admin_email)
    try:
        ok = client.post(
            f"/api/v1/apps/{app_id}/auth/platform",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert ok.status_code == 200
    finally:
        _cleanup(slug, admin_email, email)


def test_management_endpoints_members_records_audit(client):
    """管理端页面数据源：成员+角色、数据浏览（只读）、审计聚合。"""
    suffix = uuid4().hex[:8]
    slug = f"mgr-{suffix}"
    admin_email = f"mgr-{suffix}@test.local"
    stu_email = f"stu-{suffix}@test.local"
    _, admin_token = _platform_user(admin_email, "admin")
    _, stu_token = _platform_user(stu_email)
    app_id = _deployed_app(slug, admin_email)
    try:
        # 学员用平台账号登录并写一条数据（owner=本人）
        login = client.post(
            f"/api/v1/apps/{app_id}/auth/platform",
            headers={"Authorization": f"Bearer {stu_token}"},
        )
        assert login.status_code == 200
        app_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        created = client.post(
            f"/api/v1/apps/{app_id}/data/notes", headers=app_headers, json={"text": "管理端能看到"},
        )
        assert created.status_code == 200, created.text

        admin_headers = {"Authorization": f"Bearer {admin_token}"}

        members = client.get(f"/api/v1/admin/apps/{app_id}/members", headers=admin_headers)
        assert members.status_code == 200, members.text
        assert any(m["email"] == stu_email and m["roles"] == ["viewer"] for m in members.json()["items"])

        records = client.get(
            f"/api/v1/admin/apps/{app_id}/records", headers=admin_headers,
            params={"model": "notes", "env": "prod"},
        )
        assert records.status_code == 200, records.text
        assert records.json()["total"] == 1
        assert records.json()["items"][0]["data"]["text"] == "管理端能看到"

        audit = client.get(f"/api/v1/admin/apps/{app_id}/audit", headers=admin_headers)
        assert audit.status_code == 200, audit.text
        actions = {i["action"] for i in audit.json()["items"]}
        assert "app_platform.auth.platform_login" in actions
        assert "app_platform.data.create" in actions
        assert "app_platform.data.admin_browse" in actions
    finally:
        _cleanup(slug, admin_email, stu_email)
