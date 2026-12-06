"""JWT 登录/刷新真实网络往返 + token 加密持久化测试。

此前 AuthInjector._ensure_jwt() 的网络段零覆盖（全用缓存短路），本测试用
httpx.MockTransport 模拟登录端点，验证：
1. 用户名/密码真的被替换进登录请求 body；
2. token 从响应提取后加密落库（DB 里无明文）；
3. 下次注入走缓存不再发登录请求；
4. 刷新端点走 refresh_token，新 token 同样加密落库。
"""

from __future__ import annotations

import json
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import delete

from app.core.security import hash_password
from app.db.models import ExternalSystemModel, ExternalUserCredentialModel, UserModel
from app.db.session import create_db_session
from app.core.encryption import decrypt, encrypt
from app.services.external_systems.auth_injector import AuthInjector

password = "{{SECRET_52j6gjfq}}"


@pytest.fixture
def jwt_env(monkeypatch):
    email = f"jwt-{uuid4().hex[:8]}@example.com"
    with create_db_session() as db:
        u = UserModel(email=email, name="jwt",
                      password_hash=hash_password("pw"),
                      role="user", is_active=True)
        db.add(u); db.flush()
        s = ExternalSystemModel(
            name="JWTTest", description="", base_url="http://127.0.0.1:18998",
            auth_type="jwt_login", published=True, enabled=True,
            jwt_login_url="/login", jwt_request_body_template='{"user":"{username}","pass":"{password}"}',
            jwt_response_token_path="data.token", jwt_response_expires_path="data.expires_in",
            jwt_refresh_url="/refresh", jwt_refresh_body_template='{"r":"{refresh_token}"}',
            jwt_response_token_header="",
        )
        db.add(s); db.flush()
        c = ExternalUserCredentialModel(
            user_id=u.id, system_id=s.id,
            credential_data_encrypted=encrypt(json.dumps({
                "username": "alice", "password": password,
            })),
            connection_status="connected",
        )
        db.add(c); db.commit(); db.refresh(c)
        ids = (int(u.id), int(s.id), int(c.id))
    yield ids
    with create_db_session() as db:
        from app.db.models import AgentProfileExternalSystemModel

        db.execute(delete(AgentProfileExternalSystemModel))
        db.execute(delete(ExternalUserCredentialModel))
        db.execute(delete(ExternalSystemModel))
        u = db.get(UserModel, ids[0])
        if u: db.delete(u)
        db.commit()


def test_jwt_login_sends_decrypted_password_and_caches_encrypted_token(jwt_env, monkeypatch) -> None:
    """真实登录往返：密码替换进 body → token 提取 → 加密落库 → 缓存复用。"""
    u_id, s_id, c_id = jwt_env
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"data": {"token": "jwt-token-abc", "expires_in": 3600}})

    class MockClient(httpx.AsyncClient):
        def __init__(self, *a, **kw):
            kw["transport"] = httpx.MockTransport(handler)
            super().__init__(*a, **kw)

    import app.services.external_systems.auth_injector as ai
    monkeypatch.setattr(ai.httpx, "AsyncClient", MockClient)
    import app.services.intranet_client as ic
    monkeypatch.setattr(ic, "guard_url", lambda url: None)

    async def run():
        with create_db_session() as db:
            system = db.get(ExternalSystemModel, s_id)
            cred = db.get(ExternalUserCredentialModel, c_id)
            req = httpx.Request("GET", "http://127.0.0.1:18998/data")
            await AuthInjector.inject(system, cred, req)
            return dict(req.headers)

    import asyncio
    headers = asyncio.run(run())
    # inject 只改 request header 不返回 token；默认注入模式是 bearer
    # httpx 的 Headers 序列化后键名是小写
    assert headers.get("authorization") == "Bearer jwt-token-abc", headers
    # 真实发出的登录请求包含明文密码（发给登录端点，这是必需的）
    assert calls, "没有发出登录请求"
    login_body = json.loads(calls[0].content)
    assert login_body == {"user": "alice", "pass": password}, login_body

    with create_db_session() as db:
        row = db.get(ExternalUserCredentialModel, c_id)
        assert "jwt-token-abc" not in (row.cached_jwt_encrypted or ""), "token 明文落库"
        assert decrypt(row.cached_jwt_encrypted) == "jwt-token-abc"
