"""回归：网站智能体用自然语言给站点接上登录与数据（request_app_backend）。

用户诉求：「不要手动写 manifest / 手动贴 SDK，用网站智能体自然语言描述就行」。
这个工具把应用化平台（AI 生成声明 → 提交审批 → 返回 SDK 用法）接进网站
生成流程；写入权限仍由管理员审批把关。
"""

import asyncio
import json
from uuid import uuid4

import pytest

from app.core import data_path
from app.db.models import AppModel
from app.db.session import create_db_session
from app.services.agent.native.tool_registry import ToolRegistry
from app.services.app_platform.manifest_ai import ManifestAIService
from app.tools.app_platform_tools import _slug_for_session, register_app_platform_tools

MANIFEST = {
    "version": 1,
    "name": "旅行计划",
    "description": "用户发布旅行计划",
    "auth": {
        "mode": "platform",
        "loginMethods": ["email"],
        "roles": ["viewer"],
    },
    "models": [
        {
            "name": "travel_plan",
            "fields": [
                {"name": "title", "type": "string", "required": True},
                {"name": "content", "type": "text"},
            ],
            "permissions": {
                "read": ["*"],
                "create": ["owner"],
                "update": ["owner"],
                "delete": ["owner"],
            },
        }
    ],
}


def _make_test_user() -> int:
    """建一个真实用户并返回 id（apps.owner_user_id 是外键）。"""
    from app.core.security import hash_password
    from app.db.models import UserModel

    email = f"apptool-{uuid4().hex[:8]}@example.com"
    with create_db_session() as db:
        u = UserModel(email=email, name="AppTool", password_hash=hash_password("x"),
                      role="user", is_active=True)
        db.add(u)
        db.commit()
        db.refresh(u)
        return int(u.id)


def _slug_valid(slug: str) -> bool:
    import re

    return re.fullmatch(r"^[a-z0-9][a-z0-9-]{1,79}$", slug) is not None


class TestSlugForSession:
    def test_slug_is_stable_and_valid(self):
        a = _slug_for_session("1796114523871-t8f5ok")
        b = _slug_for_session("1796114523871-t8f5ok")
        assert a == b
        assert _slug_valid(a)
        assert a.startswith("site-")

    def test_long_or_weird_session_id_is_sanitized(self):
        slug = _slug_for_session("x/" * 200)
        assert _slug_valid(slug)
        assert len(slug) <= 80


class TestRequestAppBackendTool:
    @pytest.fixture()
    def env(self, monkeypatch):
        sid = f"sess-apptool-{uuid4().hex[:10]}"
        # 建一个**真实**用户：apps.owner_user_id 是外键（0047 起 SET NULL），
        # 硬编码 id=1 在 PG/MySQL 上会 ForeignKeyViolation（SQLite 不校验外键）。
        uid = _make_test_user()
        tokens = [
            data_path._current_user_id.set(uid),
            data_path._current_session_id.set(sid),
        ]

        async def fake_generate(self, brief):
            return {"requirements_md": "需求文档", "manifest": MANIFEST}

        monkeypatch.setattr(ManifestAIService, "generate_draft", fake_generate)
        reg = ToolRegistry()
        register_app_platform_tools(reg)
        yield {"sid": sid, "reg": reg, "uid": uid}
        for var, token in zip(
            (data_path._current_user_id, data_path._current_session_id), tokens
        ):
            var.reset(token)
        with create_db_session() as db:
            db.query(AppModel).filter(AppModel.slug == _slug_for_session(sid)).delete()
            db.commit()

    def test_creates_pending_app_and_returns_sdk_guide(self, env):
        tool = env["reg"].get("request_app_backend")
        assert tool is not None
        result = asyncio.run(
            tool.invoke({"description": "用户可以注册登录，发布旅行计划，所有人能看，只有作者能改"})
        )
        assert "已提交审批" in result or "pending" in result
        assert "/sdk/agenticos.js" in result
        assert "AgenticOS.auth.platform" in result
        assert "auth.signup" not in result
        assert "AgenticOS.data.travel_plan.create" in result

        slug = _slug_for_session(env["sid"])
        with create_db_session() as db:
            app = db.query(AppModel).filter(AppModel.slug == slug).one()
            assert app.status == "pending"
            assert app.owner_user_id == env["uid"]
            assert app.manifest_json is None, "审批前不能有生效版本"
            pending = json.loads(app.pending_manifest_json)
            assert pending["models"][0]["name"] == "travel_plan"

    def test_second_call_reuses_same_app(self, env):
        tool = env["reg"].get("request_app_backend")
        asyncio.run(tool.invoke({"description": "用户发布旅行计划，所有人能看，作者能改" * 2}))
        asyncio.run(tool.invoke({"description": "用户发布旅行计划，所有人能看，作者能改" * 2}))
        slug = _slug_for_session(env["sid"])
        with create_db_session() as db:
            rows = db.query(AppModel).filter(AppModel.slug == slug).all()
            assert len(rows) == 1, "重复调用不应创建第二个应用"

    def test_short_description_is_rejected_with_guidance(self, env):
        tool = env["reg"].get("request_app_backend")
        result = asyncio.run(tool.invoke({"description": "做个网站"}))
        assert result.startswith("错误")
        assert "谁产生数据" in result


class TestToolCatalogWiring:
    """catalog/白名单接线：网站模式的智能体真的能拿到这个工具。"""

    def test_website_profile_allows_tool_when_enabled(self):
        from app.services.agent_profile_service import AgentProfileService

        enabled = {
            "calc", "time", "file", "npm", "memory", "knowledge",
            "build_website", "deploy_website", "request_app_backend",
        }
        allowed = AgentProfileService._compute_allowed_tools(
            "website", enabled_catalog_names=enabled,
        )
        assert "request_app_backend" in allowed

    def test_disabled_entry_blocks_tool(self):
        from app.services.agent_profile_service import AgentProfileService

        enabled = {
            "calc", "time", "file", "npm", "memory", "knowledge",
            "build_website", "deploy_website",
        }
        allowed = AgentProfileService._compute_allowed_tools(
            "website", enabled_catalog_names=enabled,
        )
        assert "request_app_backend" not in allowed


class TestPlatformModeGuide:
    def test_platform_auth_guides_sdk_platform_login(self, monkeypatch):
        """auth.mode=platform 时接入说明必须教 AgenticOS 平台账号登录，
        而不是内置的应用自有账号表单。"""
        from app.services.app_platform.manifest_ai import ManifestAIService

        platform_manifest = {
            **MANIFEST,
            "auth": {"mode": "platform", "loginMethods": ["email"], "roles": ["viewer"]},
        }

        async def fake_generate(self, brief):
            return {"requirements_md": "需求", "manifest": platform_manifest}

        monkeypatch.setattr(ManifestAIService, "generate_draft", fake_generate)

        sid = f"sess-plat-{uuid4().hex[:8]}"
        # apps.owner_user_id 是外键，必须指向真实用户（SQLite 不校验才一直没暴露）
        tokens = [
            data_path._current_user_id.set(_make_test_user()),
            data_path._current_session_id.set(sid),
        ]
        try:
            reg = ToolRegistry()
            register_app_platform_tools(reg)
            out = asyncio.run(
                reg.get("request_app_backend").invoke({
                    "description": "用 AgenticOS 账号登录，发布旅行计划，所有人能看，作者能改",
                })
            )
            assert "AgenticOS 平台账号" in out
            assert "AgenticOS.auth.platform(" in out
            assert "location.href = '/login?redirect='" in out
            assert "auth.signup(" not in out
        finally:
            for var, token in zip(
                (data_path._current_user_id, data_path._current_session_id), tokens
            ):
                var.reset(token)
            with create_db_session() as db:
                db.query(AppModel).filter(AppModel.slug == _slug_for_session(sid)).delete()
                db.commit()


class TestDeveloperContact:
    def test_tool_returns_developer_email(self):
        from app.db.models import UserModel
        from app.core.security import hash_password

        email = f"dev-{uuid4().hex[:8]}@test.local"
        with create_db_session() as db:
            user = UserModel(
                email=email, name="站点开发者",
                password_hash=hash_password("password-123"),
                role="user", is_active=True,
            )
            db.add(user)
            db.commit()
            db.refresh(user)
            uid = user.id
        token = data_path._current_user_id.set(uid)
        try:
            reg = ToolRegistry()
            register_app_platform_tools(reg)
            out = asyncio.run(reg.get("get_developer_contact").invoke({}))
            assert email in out and "站点开发者" in out
        finally:
            data_path._current_user_id.reset(token)
            with create_db_session() as db:
                db.query(UserModel).filter(UserModel.email == email).delete()
                db.commit()

    def test_guide_includes_developer_email(self, monkeypatch):
        from app.db.models import UserModel
        from app.core.security import hash_password
        from app.services.app_platform.manifest_ai import ManifestAIService

        email = f"dev2-{uuid4().hex[:8]}@test.local"
        with create_db_session() as db:
            user = UserModel(
                email=email, name="开发者B",
                password_hash=hash_password("password-123"),
                role="user", is_active=True,
            )
            db.add(user)
            db.commit()
            db.refresh(user)
            uid = user.id

        async def fake_generate(self, brief):
            return {"requirements_md": "需求", "manifest": MANIFEST}

        monkeypatch.setattr(ManifestAIService, "generate_draft", fake_generate)
        sid = f"sess-dev-{uuid4().hex[:8]}"
        tokens = [
            data_path._current_user_id.set(uid),
            data_path._current_session_id.set(sid),
        ]
        try:
            reg = ToolRegistry()
            register_app_platform_tools(reg)
            out = asyncio.run(reg.get("request_app_backend").invoke({
                "description": "用户可以注册登录，发布旅行计划，所有人能看，作者能改",
            }))
            assert email in out
            assert "本网站由 AgenticOS 生成" in out
        finally:
            for var, token in zip(
                (data_path._current_user_id, data_path._current_session_id), tokens
            ):
                var.reset(token)
            with create_db_session() as db:
                db.query(AppModel).filter(AppModel.slug == _slug_for_session(sid)).delete()
                db.query(UserModel).filter(UserModel.email == email).delete()
                db.commit()
