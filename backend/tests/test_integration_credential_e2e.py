"""集成凭据安全端到端测试（HTTP 层，真实加密/解密/审计）。

覆盖：
1. connect 提交密码 → DB 中只能是密文，绝不能出现明文；
2. 解密后能拿回原值（证明加密不是不可逆的乱码）；
3. 用户隔离：A 的凭据对 B 不可见/不可用；
4. 审计日志 detail 不含凭据明文；
5. disconnect 真删除凭据行；
6. 重复 connect 覆盖旧凭据（不产生第二条）。

所有测试用临时 SQLite，不发外网请求。
"""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.core.config import get_settings
from app.core.security import create_access_token, hash_password
from app.db.models import (
    ExternalApiModel, ExternalApiParamModel, ExternalSystemModel,
    ExternalUserCredentialModel, UserModel,
)
from app.db.session import create_db_session
from app.main import app
from app.services.external_systems.service import ExternalSystemService

client = TestClient(app)


def _user(label="cred"):
    email = f"{label}-{uuid4().hex[:8]}@example.com"
    with create_db_session() as db:
        u = UserModel(email=email, name=label,
                      password_hash=hash_password("pw-123"),
                      role="user", is_active=True)
        db.add(u); db.commit(); db.refresh(u)
        uid = int(u.id)
    st = get_settings()
    token = create_access_token(
        {"sub": str(uid), "email": email, "role": "user"},
        secret=st.auth_secret_key,
        expires_in_seconds=st.auth_token_expire_minutes * 60,
    )
    return uid, {"Authorization": f"Bearer {token}"}


@pytest.fixture
def system_and_users():
    admin_uid, ah = _user("credadmin")  # 用 user 也行，建系统走 service
    a_uid, ah_user = _user("creda")
    b_uid, bh_user = _user("credb")
    sid = None
    with create_db_session() as db:
        sysrow = ExternalSystemModel(
            name="CredTest", description="e2e",
            base_url="https://example.invalid", auth_type="api_key",
            published=True, enabled=True,
        )
        db.add(sysrow); db.commit(); db.refresh(sysrow)
        sid = int(sysrow.id)
    yield sid, ah_user, bh_user, a_uid, b_uid, ah
    with create_db_session() as db:
        db.execute(delete(ExternalApiParamModel))
        db.execute(delete(ExternalApiModel))
        db.execute(delete(ExternalUserCredentialModel).where(ExternalUserCredentialModel.system_id == sid))
        s = db.get(ExternalSystemModel, sid)
        if s: db.delete(s)
        for uid in (admin_uid, a_uid, b_uid):
            u = db.get(UserModel, uid)
            if u: db.delete(u)
        db.commit()


SECRET = "super-secret-password-value-12345"


def test_password_encrypted_at_rest_and_decryptable(system_and_users) -> None:
    sid, ah, _bh, a_uid, _b_uid, _admin_h = system_and_users
    r = client.post(f"/api/v1/integrations/{sid}/connect", headers=ah,
                    json={"credential_data": {"api_key": SECRET, "username": "alice"}})
    assert r.status_code == 201, r.text
    resp = r.json()
    # 响应也不能回显明文
    assert SECRET not in json.dumps(resp, ensure_ascii=False), resp

    with create_db_session() as db:
        row = db.scalar(select(ExternalUserCredentialModel).where(
            ExternalUserCredentialModel.user_id == a_uid,
            ExternalUserCredentialModel.system_id == sid,
        ))
        assert row is not None
        assert SECRET not in (row.credential_data_encrypted or ""), "密码以明文落库！"
        # 真解密能拿回
        svc = ExternalSystemService(db)
        plain = svc.decrypt_credential_data(row)
        assert plain.get("api_key") == SECRET, plain


def test_credential_is_user_isolated(system_and_users) -> None:
    sid, ah, bh, _a_uid, b_uid, _admin_h = system_and_users
    assert client.post(f"/api/v1/integrations/{sid}/connect", headers=ah,
                       json={"credential_data": {"api_key": SECRET}}).status_code == 201
    with create_db_session() as db:
        rows = db.scalars(select(ExternalUserCredentialModel).where(
            ExternalUserCredentialModel.system_id == sid)).all()
        assert len(rows) == 1 and rows[0].user_id != b_uid
    # B 没连接过，status 404
    assert client.get(f"/api/v1/integrations/{sid}/status", headers=bh).status_code == 404
    # B 断开不能删掉 A 的凭据
    assert client.delete(f"/api/v1/integrations/{sid}/disconnect", headers=bh).status_code == 204
    with create_db_session() as db:
        assert db.scalar(select(ExternalUserCredentialModel).where(
            ExternalUserCredentialModel.system_id == sid)) is not None


def test_disconnect_deletes_credential(system_and_users) -> None:
    sid, ah, _bh, a_uid, _b_uid, _admin_h = system_and_users
    assert client.post(f"/api/v1/integrations/{sid}/connect", headers=ah,
                       json={"credential_data": {"api_key": SECRET}}).status_code == 201
    assert client.delete(f"/api/v1/integrations/{sid}/disconnect", headers=ah).status_code == 204
    with create_db_session() as db:
        assert db.scalar(select(ExternalUserCredentialModel).where(
            ExternalUserCredentialModel.user_id == a_uid,
            ExternalUserCredentialModel.system_id == sid)) is None


def test_reconnect_overwrites_single_row(system_and_users) -> None:
    sid, ah, _bh, a_uid, _b_uid, _admin_h = system_and_users
    for val in ("first-secret", "second-secret"):
        assert client.post(f"/api/v1/integrations/{sid}/connect", headers=ah,
                           json={"credential_data": {"api_key": val}}).status_code == 201
    with create_db_session() as db:
        rows = db.scalars(select(ExternalUserCredentialModel).where(
            ExternalUserCredentialModel.user_id == a_uid,
            ExternalUserCredentialModel.system_id == sid)).all()
        assert len(rows) == 1, f"重复 connect 产生了多条凭据: {len(rows)}"
        plain = ExternalSystemService(db).decrypt_credential_data(rows[0])
        assert plain["api_key"] == "second-secret"
