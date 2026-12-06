"""集成模块真实 HTTP 端到端测试（TestClient）。

覆盖此前完全无测试的路径：
- external-systems admin：系统 CRUD、API CRUD、OpenAPI preview/confirm
- integrations 用户端：categories（匿名）、connect/status/disconnect/my-connections
- 权限拒绝路径（普通用户访问 admin 端点应 403）

全部用临时 SQLite（conftest 隔离），不发真实外网请求：
OpenAPI preview 传内联 openapi_json，API test 端点不在本文件覆盖（需 mock httpx）。
"""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from app.core.config import get_settings
from app.core.security import create_access_token, hash_password
from app.db.models import (
    ExternalApiModel,
    ExternalApiParamModel,
    ExternalSystemModel,
    ExternalUserCredentialModel,
    UserModel,
)
from app.db.session import create_db_session
from app.main import app

client = TestClient(app)


def _create_user(role: str = "admin") -> tuple[int, str]:
    email = f"integ-{uuid4().hex}@example.com"
    with create_db_session() as db:
        u = UserModel(
            email=email, name=email.split("@", 1)[0],
            password_hash=hash_password("pw-123"),
            role=role, is_active=True,
        )
        db.add(u); db.commit(); db.refresh(u)
        return int(u.id), email


def _auth(user_id: int, email: str, role: str) -> dict[str, str]:
    st = get_settings()
    token = create_access_token(
        {"sub": str(user_id), "email": email, "role": role},
        secret=st.auth_secret_key,
        expires_in_seconds=st.auth_token_expire_minutes * 60,
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def admins():
    ids = []
    def make(role="admin"):
        uid, email = _create_user(role)
        ids.append(uid)
        return _auth(uid, email, role)
    yield make
    with create_db_session() as db:
        from app.db.models import AgentProfileExternalSystemModel

        db.execute(delete(AgentProfileExternalSystemModel))
        db.execute(delete(ExternalApiParamModel))
        db.execute(delete(ExternalApiModel))
        db.execute(delete(ExternalUserCredentialModel))
        db.execute(delete(ExternalSystemModel))
        for uid in ids:
            u = db.get(UserModel, uid)
            if u: db.delete(u)
        db.commit()


def test_admin_system_and_api_crud_roundtrip(admins) -> None:
    h = admins("admin")
    created = client.post(
        "/api/v1/external-systems",
        headers=h,
        json={"name": "TestSys", "description": "e2e",
              "base_url": "https://example.invalid", "auth_type": "none"},
    )
    assert created.status_code == 201, created.text
    sid = created.json()["id"]
    try:
        assert client.get("/api/v1/external-systems", headers=h).status_code == 200
        assert client.get(f"/api/v1/external-systems/{sid}", headers=h).status_code == 200
        patched = client.patch(f"/api/v1/external-systems/{sid}", headers=h, json={"description": "updated"})
        assert patched.status_code == 200, patched.text

        api = client.post(
            f"/api/v1/external-systems/{sid}/apis", headers=h,
            json={"name": "list_things", "display_name": "List Things", "method": "GET", "path": "/things",
                  "description": "list", "params": [], "auth_type": "none"},
        )
        assert api.status_code == 201, api.text
        aid = api.json()["id"]
        assert client.get(f"/api/v1/external-systems/{sid}/apis", headers=h).status_code == 200
        assert client.get(f"/api/v1/external-systems/{sid}/apis/{aid}", headers=h).status_code == 200
        assert client.patch(f"/api/v1/external-systems/{sid}/apis/{aid}", headers=h,
                            json={"description": "u2"}).status_code == 200
        assert client.delete(f"/api/v1/external-systems/{sid}/apis/{aid}", headers=h).status_code == 204
    finally:
        assert client.delete(f"/api/v1/external-systems/{sid}", headers=h).status_code == 204


def test_openapi_preview_and_confirm(admins) -> None:
    """内联 OpenAPI spec 真实解析 + 确认落库。"""
    h = admins("admin")
    spec = {
        "openapi": "3.0.0",
        "info": {"title": "InlineAPI", "version": "1.0.0"},
        "servers": [{"url": "https://example.invalid"}],
        "paths": {
            "/items/{item_id}": {
                "get": {
                    "operationId": "getItem", "summary": "Get item",
                    "parameters": [{"name": "item_id", "in": "path", "required": True,
                                    "schema": {"type": "string"}}],
                    "responses": {"200": {"description": "ok"}},
                }
            }
        },
    }
    preview = client.post(
        "/api/v1/external-systems/import-openapi/preview",
        headers=h, json={"openapi_json": json.dumps(spec)},
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body.get("system_name"), f"preview 无系统名: {body}"
    confirmed = client.post(
        "/api/v1/external-systems/import-openapi/confirm", headers=h, json=body,
    )
    assert confirmed.status_code == 201, confirmed.text
    sid = confirmed.json().get("id")
    if sid:
        assert client.delete(f"/api/v1/external-systems/{sid}", headers=h).status_code == 204


def test_user_integrations_flow(admins) -> None:
    """用户端 connect → status → my/connections → disconnect 全流程。"""
    h_admin = admins("admin")
    h_user = admins("user")
    created = client.post(
        "/api/v1/external-systems", headers=h_admin,
        json={"name": "UserConn", "description": "d",
              "base_url": "https://example.invalid", "auth_type": "none",
              "published": True},
    )
    assert created.status_code == 201, created.text
    sid = created.json()["id"]
    try:
        # categories 匿名可访问
        assert client.get("/api/v1/integrations/categories").status_code == 200
        assert client.get("/api/v1/integrations", headers=h_user).status_code == 200
        assert client.get(f"/api/v1/integrations/{sid}", headers=h_user).status_code == 200
        conn = client.post(
            f"/api/v1/integrations/{sid}/connect", headers=h_user,
            # 正确字段名是 credential_data（不是 credentials），否则 Pydantic
            # 静默忽略、存的是空凭据 —— 这个全流程就白测了。
            json={"credential_data": {"api_key": "dummy"}},
        )
        assert conn.status_code == 201, conn.text
        assert client.get(f"/api/v1/integrations/{sid}/status", headers=h_user).status_code == 200
        mine = client.get("/api/v1/integrations/my/connections", headers=h_user)
        assert mine.status_code == 200 and mine.json()["items"], mine.text
        assert client.delete(f"/api/v1/integrations/{sid}/disconnect", headers=h_user).status_code == 204
    finally:
        assert client.delete(f"/api/v1/external-systems/{sid}", headers=h_admin).status_code == 204


def test_admin_endpoints_deny_plain_user(admins) -> None:
    h_user = admins("user")
    assert client.get("/api/v1/external-systems", headers=h_user).status_code == 403
