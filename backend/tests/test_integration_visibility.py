"""集成可见性契约：private 仅创建者可见，public 有后台权限者可见，都需绑定智能体。"""
from __future__ import annotations

from uuid import uuid4

from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.security import create_access_token, hash_password
from app.db.models import UserModel
from app.db.session import create_db_session
from app.main import app
from tests.conftest import safe_delete_users

client = TestClient(app)


def _make_user(role: str) -> tuple[str, dict[str, str]]:
    email = f"vis-{role}-{uuid4().hex[:8]}@example.com"
    with create_db_session() as db:
        u = UserModel(
            email=email, name=f"vis {role}",
            password_hash=hash_password("pw"),
            role=role, is_active=True,
        )
        db.add(u)
        db.commit()
        db.refresh(u)
        uid = int(u.id)
    token = create_access_token({"sub": str(uid)}, secret=get_settings().auth_secret_key, expires_in_seconds=3600)
    return email, {"Authorization": f"Bearer {token}"}


def test_private_visible_only_to_creator_in_admin_list():
    email_a, ha = _make_user("admin")
    email_b, hb = _make_user("admin")
    try:
        r = client.post("/api/v1/external-systems", headers=ha, json={
            "name": f"private-{uuid4().hex[:6]}", "base_url": "http://p.local",
            "auth_type": "api_key", "visibility": "private",
        })
        assert r.status_code in (200, 201), r.text
        created = r.json()
        assert created["visibility"] == "private"

        ids_a = [s["id"] for s in client.get("/api/v1/external-systems", headers=ha).json()["items"]]
        ids_b = [s["id"] for s in client.get("/api/v1/external-systems", headers=hb).json()["items"]]
        assert created["id"] in ids_a, "创建者应看到自己的私有集成"
        assert created["id"] not in ids_b, "其他管理员不应看到私有集成"
    finally:
        safe_delete_users(email_a, email_b)


def test_public_visible_to_all_admin_users():
    email_a, ha = _make_user("admin")
    email_b, hb = _make_user("admin")
    try:
        r = client.post("/api/v1/external-systems", headers=ha, json={
            "name": f"public-{uuid4().hex[:6]}", "base_url": "http://pub.local",
            "auth_type": "api_key", "visibility": "public",
        })
        assert r.status_code in (200, 201), r.text
        created = r.json()
        ids_b = [s["id"] for s in client.get("/api/v1/external-systems", headers=hb).json()["items"]]
        assert created["id"] in ids_b, "公开集成应对所有有后台权限者可见"
    finally:
        safe_delete_users(email_a, email_b)
