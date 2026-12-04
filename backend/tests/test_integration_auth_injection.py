"""集成鉴权注入契约：api_key / bearer / basic / custom / none 各类型的出站 header。

这是"配置 API 鉴权后到底有没有正确注入"的核心回归。用真实 AuthInjector +
加密凭据 + httpx.Request，验证 header/query 的实际形态。
"""
from __future__ import annotations

import base64
import json
from uuid import uuid4

import httpx
import pytest

from app.core.encryption import encrypt
from app.db.models import ExternalSystemModel, ExternalUserCredentialModel, UserModel
from app.db.session import create_db_session
from app.services.external_systems.auth_injector import AuthInjector
from tests.conftest import safe_delete_users


@pytest.fixture
def ctx():
    email = f"authinj-{uuid4().hex[:8]}@example.com"
    with create_db_session() as db:
        u = UserModel(email=email, name="authinj", password_hash="x", role="user", is_active=True)
        db.add(u); db.commit(); db.refresh(u)
        uid = int(u.id)
    yield email, uid
    safe_delete_users(email)


def _system(uid: int, auth_type: str, *, headers: dict | None = None) -> ExternalSystemModel:
    return ExternalSystemModel(
        name=f"sys-{auth_type}", description="", base_url="https://example.com",
        auth_type=auth_type, credential_template_json="{}", headers_json=json.dumps(headers or {}),
        created_by=uid, visibility="public",
    )


def _cred(uid: int, sid: int, data: dict) -> ExternalUserCredentialModel:
    return ExternalUserCredentialModel(
        user_id=uid, system_id=sid,
        credential_data_encrypted=encrypt(json.dumps(data, ensure_ascii=False)),
    )


@pytest.mark.asyncio
async def test_api_key_header_and_query_injection(ctx):
    email, uid = ctx
    with create_db_session() as db:
        sys = _system(uid, "api_key"); db.add(sys); db.commit(); db.refresh(sys)
        sid = int(sys.id)
        cred = _cred(uid, sid, {"key": "abc123", "header_name": "X-API-Key", "inject_in": "header"})
        db.add(cred); db.commit(); db.refresh(cred)
        # 从 session 取出已附加到 sys 的对象，注入需要 ExternalSystemModel
        req = httpx.Request("GET", "https://example.com/list")
        await AuthInjector.inject(sys, cred, req)
        assert req.headers["X-API-Key"] == "abc123"

        req2 = httpx.Request("GET", "https://example.com/list")
        cred2 = _cred(uid, sid, {"key": "q9", "inject_in": "query", "param_name": "api_key"})
        await AuthInjector.inject(sys, cred2, req2)
        assert req2.url.params["api_key"] == "q9"


@pytest.mark.asyncio
async def test_bearer_basic_custom_none_injection(ctx):
    email, uid = ctx
    with create_db_session() as db:
        for auth_type, data, check in [
            ("bearer", {"token": "tok-1"}, lambda r: r.headers.get("Authorization") == "Bearer tok-1"),
            ("basic", {"username": "admin", "password": "s3cr3t"},
             lambda r: r.headers.get("Authorization") == "Basic " + base64.b64encode(b"admin:s3cr3t").decode()),
            ("custom", {"headers": {"X-Custom": "v1"}}, lambda r: r.headers.get("X-Custom") == "v1"),
        ]:
            sys = _system(uid, auth_type); db.add(sys); db.commit(); db.refresh(sys)
            cred = _cred(uid, int(sys.id), data); db.add(cred); db.commit(); db.refresh(cred)
            req = httpx.Request("GET", "https://example.com/x")
            await AuthInjector.inject(sys, cred, req)
            assert check(req), f"{auth_type} 注入失败: {dict(req.headers)}"

        # none：不注入凭据，只保留固定 header
        sys = _system(uid, "none", headers={"X-Fixed": "h"})
        db.add(sys); db.commit(); db.refresh(sys)
        cred = _cred(uid, int(sys.id), {"token": "should-not-appear"})
        db.add(cred); db.commit(); db.refresh(cred)
        req = httpx.Request("GET", "https://example.com/x")
        await AuthInjector.inject(sys, cred, req)
        assert req.headers.get("X-Fixed") == "h"
        assert "should-not-appear" not in str(dict(req.headers))
