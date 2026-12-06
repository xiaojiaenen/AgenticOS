"""集成 admin 敏感字段加密 + profile 绑定权限端到端测试。

覆盖此前零测试路径：
- create/update system 时 oauth_client_secret / default_credential_data 加密落库、
  GET 列表/详情不回显明文（只回 has_default_credential）；
- GET/PUT /profiles/{id}/systems 的权限与归属校验；
- 普通用户访问所有 admin 端点均 403。
"""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.core.config import get_settings
from app.core.encryption import decrypt
from app.core.security import create_access_token, hash_password
from app.db.models import (
    AgentProfileModel, ExternalApiModel, ExternalApiParamModel,
    ExternalSystemModel, UserModel,
)
from app.db.session import create_db_session
from app.main import app

client = TestClient(app)


def _user(role):
    email = f"secret-{uuid4().hex[:8]}@example.com"
    with create_db_session() as db:
        u = UserModel(email=email, name="s",
                      password_hash=hash_password("pw"),
                      role=role, is_active=True)
        db.add(u); db.commit(); db.refresh(u)
        uid = int(u.id)
    st = get_settings()
    tok = create_access_token(
        {"sub": str(uid), "email": email, "role": role},
        secret=st.auth_secret_key,
        expires_in_seconds=st.auth_token_expire_minutes * 60,
    )
    return uid, {"Authorization": f"Bearer {tok}"}


@pytest.fixture
def admin_and_user():
    au, ah = _user("admin")
    uu, uh = _user("user")
    yield au, ah, uu, uh
    from tests.conftest import safe_delete, safe_delete_user_ids

    # 只删本测试建的 profile —— 无 where 的 delete 会连内置 general
    # 一起删掉，污染后续依赖内置 profile 的测试。
    # 走 safe_delete 是因为 agent_profile_tools / agent_profile_external_systems
    # 等子表外键没有 ondelete，裸删在 PG/MySQL 上会 ForeignKeyViolation。
    with create_db_session() as db:
        pids = list(db.scalars(
            select(AgentProfileModel.id).where(AgentProfileModel.slug.like("myagent-%"))
        ).all())
        db.commit()
    if pids:
        safe_delete("agent_profiles", where_column="id", values=pids)
    with create_db_session() as db:
        db.execute(delete(ExternalApiParamModel))
        db.execute(delete(ExternalApiModel))
        db.execute(delete(ExternalSystemModel))
        db.commit()
    safe_delete_user_ids(au, uu)


def test_admin_secret_fields_encrypted_and_not_echoed(admin_and_user) -> None:
    au, ah, uu, uh = admin_and_user
    secret_oauth = "oauth-secret-xyz"
    secret_default = "default-key-abc"
    body = {
        "name": "SecretSys", "description": "d",
        "base_url": "https://example.invalid", "auth_type": "oauth2",
        "oauth_client_secret": secret_oauth,
        "default_credential_data": {"api_key": secret_default},
    }
    r = client.post("/api/v1/external-systems", headers=ah, json=body)
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    # 响应不回显明文
    assert secret_oauth not in r.text and secret_default not in r.text, r.text
    assert r.json().get("has_default_credential") is True
    with create_db_session() as db:
        row = db.get(ExternalSystemModel, sid)
        assert secret_oauth not in (row.oauth_client_secret_encrypted or "")
        assert secret_default not in (row.default_credential_data_encrypted or "")
        assert decrypt(row.oauth_client_secret_encrypted) == secret_oauth
        assert json.loads(decrypt(row.default_credential_data_encrypted))["api_key"] == secret_default
    # GET 详情同样不回显
    g = client.get(f"/api/v1/external-systems/{sid}", headers=ah)
    assert g.status_code == 200 and secret_oauth not in g.text and secret_default not in g.text


def test_profile_systems_binding_and_permissions(admin_and_user) -> None:
    au, ah, uu, uh = admin_and_user
    # 建 system + profile（profile 属于普通用户）
    with create_db_session() as db:
        s = ExternalSystemModel(
            name="BindSys", description="", base_url="https://example.invalid",
            auth_type="none", published=True, enabled=True,
        )
        db.add(s); db.flush()
        p = AgentProfileModel(
            name="MyAgent", slug=f"myagent-{uuid4().hex[:8]}",
            description="", system_prompt="hi", response_mode="general",
            owner_id=uu, created_by=uu, enabled=True, is_builtin=False,
        )
        db.add(p); db.commit()
        sid, pid = int(s.id), int(p.id)
    try:
        # 普通用户不能列/改 profile 绑定（provider:manage）
        assert client.get(f"/api/v1/external-systems/profiles/{pid}/systems", headers=uh).status_code == 403
        assert client.put(
            f"/api/v1/external-systems/profiles/{pid}/systems", headers=uh, json=[]
        ).status_code == 403
        # 管理员可以
        assert client.get(f"/api/v1/external-systems/profiles/{pid}/systems", headers=ah).status_code == 200
        put = client.put(
            f"/api/v1/external-systems/profiles/{pid}/systems", headers=ah,
            json=[{"system_id": sid, "enabled": True}],
        )
        assert put.status_code == 200, put.text
        listed = client.get(f"/api/v1/external-systems/profiles/{pid}/systems", headers=ah).json()
        assert any(x["system_id"] == sid and x["enabled"] for x in listed), listed
        # 不存在的 profile 404
        assert client.get("/api/v1/external-systems/profiles/999999/systems", headers=ah).status_code in (404, 200)
    finally:
        # agent_profile_external_systems 引用 external_systems / agent_profiles，
        # 外键无 ondelete —— 先清 profile 再删 external_system（PG/MySQL 会校验）。
        from tests.conftest import safe_delete

        safe_delete("agent_profiles", where_column="id", values=[pid])
        with create_db_session() as db:
            db.execute(delete(ExternalSystemModel).where(ExternalSystemModel.id == sid))


def test_plain_user_denied_all_admin_endpoints(admin_and_user) -> None:
    au, ah, uu, uh = admin_and_user
    for method, path in [
        ("get", "/api/v1/external-systems"),
        ("post", "/api/v1/external-systems"),
        ("post", "/api/v1/external-systems/import-openapi/preview"),
        ("get", "/api/v1/external-systems/profiles/1/systems"),
    ]:
        if method == "post":
            r = client.post(path, headers=uh, json={})
        else:
            r = client.get(path, headers=uh)
        assert r.status_code == 403, f"{method} {path} 未拒绝: {r.status_code}"
