"""回收站契约：软删项可列出、恢复、物理清除；权限点 system:dangerous。"""
from __future__ import annotations

from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.security import create_access_token, hash_password
from app.core.config import get_settings
from app.db.models import UserModel
from app.db.session import create_db_session
from app.main import app
from app.services.soft_delete import soft_delete
from tests.conftest import safe_delete_users

client = TestClient(app)


def _make_admin() -> tuple[str, dict[str, str]]:
    email = f"recycle-{uuid4().hex[:8]}@example.com"
    with create_db_session() as db:
        u = UserModel(
            email=email, name="回收站管理员",
            password_hash=hash_password("pw"),
            role="superadmin", is_active=True,
        )
        db.add(u)
        db.commit()
        db.refresh(u)
        uid = int(u.id)
    token = create_access_token({"sub": str(uid)}, secret=get_settings().auth_secret_key, expires_in_seconds=3600)
    return email, {"Authorization": f"Bearer {token}"}


def test_recycle_bin_list_restore_purge():
    email, headers = _make_admin()
    victim_email = ''
    try:
        # 造一个软删用户
        with create_db_session() as db:
            victim_email = f"victim-{uuid4().hex[:8]}@example.com"
            v = UserModel(
                email=victim_email, name="待恢复",
                password_hash=hash_password("pw"),
                role="user", is_active=True,
            )
            db.add(v)
            db.commit()
            db.refresh(v)
            vid = int(v.id)
            soft_delete(v, db)
            db.commit()

        r = client.get("/api/v1/recycle-bin", headers=headers)
        assert r.status_code == 200, r.text
        item = next((i for i in r.json()["items"] if i["kind"] == "user" and i["id"] == vid), None)
        assert item is not None
        assert item["deleted_at"]

        # 恢复
        r = client.post("/api/v1/recycle-bin/restore", json={"kind": "user", "id": vid}, headers=headers)
        assert r.status_code == 200, r.text
        with create_db_session() as db:
            restored = db.get(UserModel, vid)
            assert restored is not None and restored.deleted_at is None

        # 再软删 -> 物理清除
        with create_db_session() as db:
            v = db.get(UserModel, vid)
            soft_delete(v, db)
            db.commit()
        r = client.request("DELETE", "/api/v1/recycle-bin/purge", json={"kind": "user", "id": vid}, headers=headers)
        assert r.status_code == 200, r.text
        with create_db_session() as db:
            assert db.scalar(
                select(UserModel).where(UserModel.id == vid).execution_options(include_deleted=True)
            ) is None
    finally:
        safe_delete_users(email, victim_email)
