"""对话中调用集成工具的端到端契约：tool handler → 鉴权注入 → 出站请求。

覆盖"配置完集成后 agent 真的能带着凭据调用成功"这条主链路。
HTTP 层 mock，其余（系统/API/凭据/tool builder/鉴权注入）全走真实代码。
"""
from __future__ import annotations

import json
from uuid import uuid4

import httpx
import pytest

from app.core.encryption import encrypt
from app.db.models import (
    ExternalApiModel, ExternalSystemModel,
    ExternalUserCredentialModel, UserModel,
)
from app.db.session import create_db_session
from app.services.agent.native.tool_registry import ToolRegistry
from app.services.external_systems.tool_builder import register_external_tools
from tests.conftest import safe_delete_users


@pytest.mark.asyncio
async def test_tool_handler_injects_api_key_credential(monkeypatch):
    email = f"toolcall-{uuid4().hex[:8]}@example.com"
    with create_db_session() as db:
        u = UserModel(email=email, name="toolcall", password_hash="x", role="user", is_active=True)
        db.add(u); db.commit(); db.refresh(u)
        uid = int(u.id)

        sys = ExternalSystemModel(
            name="TestDS", base_url="http://127.0.0.1:9999", auth_type="api_key",
            description="", credential_template_json=json.dumps({"fields": []}),
            headers_json="{}", published=True, enabled=True, created_by=uid, visibility="public",
        )
        db.add(sys); db.commit(); db.refresh(sys)
        sid = int(sys.id)

        db.add(ExternalApiModel(
            system_id=sid, name="list_projects", display_name="项目列表",
            description="列出项目", method="GET", path="/projects",
            enabled=True, requires_approval=False, timeout_seconds=10,
        ))
        db.add(ExternalUserCredentialModel(
            user_id=uid, system_id=sid,
            credential_data_encrypted=encrypt(json.dumps({"key": "tok-xyz", "header_name": "token"})),
            connection_status="connected",
        ))
        db.commit()

    captured: dict = {}

    async def fake_send(self, request, **kwargs):
        captured["url"] = str(request.url)
        captured["token"] = request.headers.get("token")
        return httpx.Response(200, text='{"ok": true}', request=request)

    import app.services.intranet_client as ic

    monkeypatch.setattr(ic, "guard_url", lambda url: None)
    monkeypatch.setattr(httpx.AsyncClient, "send", fake_send)

    try:
        from app.services.external_system_service import set_ext_user_id

        set_ext_user_id(uid)  # type: ignore[attr-defined]

        with create_db_session() as db:
            registry = ToolRegistry()
            registered = register_external_tools(registry, [sid], db)
            assert registered, f"工具未注册: {registered}"

            tool = registry.get("testds")
            assert tool is not None, f"找不到集成工具 testds，已注册: {registry.list_tools()}"

            result = await tool.handler(api_name="list_projects", params={})

        assert captured.get("token") == "tok-xyz", f"鉴权未注入: {captured}"
        assert "projects" in captured.get("url", "")
        assert '"status_code": 200' in result and 'ok' in result, f"工具结果异常: {result}"
    finally:
        safe_delete_users(email)


def test_factory_keeps_integration_tool_when_allowed_tools_set(monkeypatch):
    """回归：profile 有 allowed_tools 白名单时，集成工具不能被裁掉。

    曾因白名单裁剪把动态注册的 dolphinscheduler 移除，导致用户配了集成
    但对话里 agent 看不到工具。
    """
    from app.services.agent.factory import AgentFactory
    from app.services.agent_profile_service import RuntimeAgentProfile

    profile = RuntimeAgentProfile(
        profile_id=1, name="general", slug="general", response_mode="general",
        system_prompt="test", builtin_tools=("calc", "time"), approval_tools=frozenset(),
        signature=(), skills=(), external_system_ids=(999,), allowed_tools=("calc", "time"),
    )

    # mock register_external_tools：模拟注册一个集成工具
    import app.services.external_system_service as ess

    def fake_register(registry, system_ids, db, user_id=None):
        registry.tool(name="fake_integration", display_name="Fake", description="d",
                      parameters={"type": "object", "properties": {}})(lambda: "{}")
        return ["fake_integration"]

    monkeypatch.setattr(ess, "register_external_tools", fake_register)

    # _build_tool_registry 内部 from app.services.external_system_service import register_external_tools，
    # 上面 monkeypatch 已生效
    tools, ext_instruction = AgentFactory._build_tool_registry(profile, ext_user_id=1)
    names = [t.name for t in tools.list_tools()]
    assert "fake_integration" in names, f"集成工具被白名单裁掉: {names}"
    assert "你已连接" in ext_instruction
