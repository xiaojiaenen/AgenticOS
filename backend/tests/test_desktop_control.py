"""Desktop control plane: online tool authorization, catalog and installation."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.api.v1.endpoints.desktop_model import server_chat_model
from app.db.models import SkillModel, UserInstalledExtensionModel, UserModel
from app.db.session import create_db_session
from app.main import app
from tests.test_auth import cleanup_test_users

client = TestClient(app)


def test_desktop_authorize_and_catalog() -> None:
    email = f"desktop-{uuid4().hex}@example.com"
    password = "password-123"
    try:
        reg = client.post(
            "/api/v1/auth/register",
            json={"email": email, "name": "Desktop Admin", "password": password},
        )
        assert reg.status_code == 201
        token = reg.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        # Without JWT the online gate rejects.
        assert client.post("/api/v1/desktop/authorize", json={"tool": "read_file"}).status_code == 401

        # Read-only local tool is allowed; write and shell require confirmation.
        allowed = client.post(
            "/api/v1/desktop/authorize",
            json={"tool": "read_file", "args": {"path": "a.txt"}, "origin": "local"},
            headers=headers,
        )
        assert allowed.status_code == 200
        assert allowed.json()["decision"] == "allow"
        assert allowed.json()["permission"] == "desktop:local_read"

        approval = client.post(
            "/api/v1/desktop/authorize",
            json={"tool": "write_file", "args": {"path": "a.txt"}, "origin": "local"},
            headers=headers,
        )
        assert approval.status_code == 200
        assert approval.json()["decision"] == "approval"
        assert approval.json()["permission"] == "desktop:local_write"

        cloud = client.post(
            "/api/v1/desktop/authorize",
            json={"tool": "cloud_catalog", "args": {}, "origin": "local"},
            headers=headers,
        )
        assert cloud.status_code == 200
        assert cloud.json()["permission"] == "desktop:cloud_tool"

        mcp = client.post(
            "/api/v1/desktop/authorize",
            json={"tool": "mcp__demo", "args": {}, "origin": "mcp:demo"},
            headers=headers,
        )
        assert mcp.status_code == 200
        assert mcp.json()["permission"] == "desktop:mcp_install"

        catalog = client.get("/api/v1/desktop/catalog", headers=headers)
        assert catalog.status_code == 200
        body = catalog.json()
        assert body["can_install_skill"] is True
        assert body["can_install_mcp"] is True
        assert body["installed_skills"] == []
        assert body["installed_mcp"] == []

        # The desktop client always syncs the server's primary chat model.
        model_info = client.get("/api/v1/desktop/model", headers=headers)
        assert model_info.status_code == 200
        assert model_info.json()["model"]
        assert body["model"] == model_info.json()["model"]

        # Create one Skill and verify install/uninstall roundtrip.
        skill = client.post(
            "/api/v1/skills",
            json={"name": "desktop-test-skill", "slug": "desktop-test-skill", "instruction": "# demo"},
            headers=headers,
        )
        assert skill.status_code == 201
        skill_id = skill.json()["id"]

        # Uninstalled skills do not expose their instruction.
        before = client.get("/api/v1/desktop/catalog", headers=headers).json()
        entry_before = next(s for s in before["skills"] if s["id"] == skill_id)
        assert entry_before["instruction"] is None

        installed = client.post(
            "/api/v1/desktop/install",
            json={"kind": "skill", "item_id": skill_id, "installed": True},
            headers=headers,
        )
        assert installed.status_code == 204
        after = client.get("/api/v1/desktop/catalog", headers=headers).json()
        assert skill_id in after["installed_skills"]
        entry_after = next(s for s in after["skills"] if s["id"] == skill_id)
        assert entry_after["instruction"] and "demo" in entry_after["instruction"]

        uninstalled = client.post(
            "/api/v1/desktop/install",
            json={"kind": "skill", "item_id": skill_id, "installed": False},
            headers=headers,
        )
        assert uninstalled.status_code == 204
        reverted = client.get("/api/v1/desktop/catalog", headers=headers).json()
        assert skill_id not in reverted["installed_skills"]
        assert next(s for s in reverted["skills"] if s["id"] == skill_id)["instruction"] is None

        audit = client.post(
            "/api/v1/desktop/audit",
            json={"action": "tool.execute", "tool": "read_file", "result": "allow", "detail": {"ok": True}},
            headers=headers,
        )
        assert audit.status_code == 204

        update = client.get("/api/v1/desktop/update", headers=headers)
        assert update.status_code == 200
        assert "version" in update.json()
        assert "download_url" in update.json()
    finally:
        with create_db_session() as db:
            user_ids = db.scalars(select(UserModel.id).where(UserModel.email == email)).all()
            if user_ids:
                db.execute(
                    delete(UserInstalledExtensionModel).where(
                        UserInstalledExtensionModel.user_id.in_(user_ids)
                    )
                )
            db.execute(delete(SkillModel).where(SkillModel.slug == "desktop-test-skill"))
        cleanup_test_users(email)


def test_desktop_chat_completions_uses_server_model() -> None:
    """Desktop completions ignore the client model and preserve tool_call deltas."""
    email = f"desktop-model-{uuid4().hex}@example.com"
    password = "password-123"
    expected_model = server_chat_model()["model"]

    class FakeCompletions:
        def __init__(self) -> None:
            self.calls: list[dict] = []

        async def create(self, **kwargs):
            self.calls.append(kwargs)
            if kwargs.get("stream"):
                async def stream():
                    yield {
                        "choices": [{"delta": {"tool_calls": [
                            {"index": 0, "id": "call_1", "type": "function",
                             "function": {"name": "read_file", "arguments": "{\"path\":"}}
                        ]}}],
                    }
                    yield {
                        "choices": [{"delta": {"tool_calls": [
                            {"index": 0, "function": {"arguments": "\"a.txt\"}"}}
                        ]}}],
                    }
                    yield {
                        "choices": [{"delta": {}, "finish_reason": "tool_calls"}],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                    }
                return stream()
            return {
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "model": kwargs["model"],
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
            }

    completions = FakeCompletions()
    gateway = SimpleNamespace(
        model_name=expected_model,
        _sampling={},
        _extra_body={},
        _output_token_parameter="max_tokens",
        client=SimpleNamespace(chat=SimpleNamespace(completions=completions)),
    )

    try:
        reg = client.post(
            "/api/v1/auth/register",
            json={"email": email, "name": "Desktop Model", "password": password},
        )
        assert reg.status_code == 201
        headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

        with (
            patch("app.api.v1.endpoints.desktop_model.check_daily_quota", return_value=None),
            patch("app.api.v1.endpoints.desktop_model.build_gateway_for_active_provider", return_value=gateway),
            patch("app.api.v1.endpoints.desktop_model.record_direct_usage", new_callable=AsyncMock) as usage_mock,
        ):
            resp = client.post(
                "/api/v1/desktop/chat/completions",
                json={
                    "model": "client-forged-model",
                    "messages": [{"role": "user", "content": "hi"}],
                    "tools": [{"type": "function", "function": {"name": "read_file", "parameters": {}}}],
                },
                headers=headers,
            )
            assert resp.status_code == 200
            assert resp.json()["model"] == expected_model
            assert completions.calls[-1]["model"] == expected_model
            assert completions.calls[-1]["tools"][0]["function"]["name"] == "read_file"
            assert usage_mock.await_count == 1
            assert usage_mock.await_args.kwargs["model_name"] == expected_model

            streamed = client.post(
                "/api/v1/desktop/chat/completions",
                json={
                    "model": "client-forged-model",
                    "messages": [{"role": "user", "content": "hi"}],
                    "stream": True,
                },
                headers=headers,
            )
            assert streamed.status_code == 200
            text = streamed.text
            assert '"model": "' + expected_model + '"' in text
            assert "read_file" in text
            assert "a.txt" in text
            assert "data: [DONE]" in text
            assert completions.calls[-1]["model"] == expected_model
            assert usage_mock.await_count == 2
    finally:
        cleanup_test_users(email)
