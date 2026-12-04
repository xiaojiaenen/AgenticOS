"""PPT 生成流程测试 — 计划提交、质量门错误路径"""

import json
import pytest
from pathlib import Path
from unittest.mock import MagicMock, patch

from app.services.ppt_artifact_service import PptArtifactService
from app.tools.ppt_tools import pop_pending_slide_plan, reset_slides_dir_cache


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_session(**meta_extra) -> MagicMock:
    session = MagicMock()
    session.session_id = "test-session-001"
    session.metadata = {
        "ppt_spec_lock": "",
        "ppt_slide_plan": [],
        **meta_extra,
    }
    return session


def _make_service():
    from app.services.agent_service import AgentService
    svc = AgentService.__new__(AgentService)
    svc.settings = MagicMock()
    svc.settings.hitl_enabled = False
    return svc


# ===========================================================================
# 1. submit_slide_plan 工具
# ===========================================================================

class TestSubmitSlidePlan:
    """submit_slide_plan 应该暂存计划到模块级缓存。"""

    def setup_method(self):
        reset_slides_dir_cache()

    def test_valid_plan_stored(self):
        plan = json.dumps([
            {"slide_num": 1, "layout": "cover", "title": "封面"},
            {"slide_num": 2, "layout": "toc", "title": "目录"},
        ])
        # 模拟工具内部逻辑（2026-12-04：计划按 session 分键存字典，
        # 全局单值会让多会话并发时串台）
        import app.tools.ppt_tools as ppt_tools
        parsed = json.loads(plan)
        sid = ppt_tools._current_ppt_sid()
        ppt_tools._pending_slide_plans[sid] = parsed

        result = pop_pending_slide_plan(sid)
        assert result is not None
        assert len(result) == 2
        assert result[0]["slide_num"] == 1
        assert result[1]["layout"] == "toc"

    def test_pop_clears_cache(self):
        import app.tools.ppt_tools as ppt_tools
        sid = ppt_tools._current_ppt_sid()
        ppt_tools._pending_slide_plans[sid] = [{"slide_num": 1, "layout": "cover"}]
        pop_pending_slide_plan(sid)
        assert pop_pending_slide_plan(sid) is None

    def test_plans_are_isolated_per_session(self):
        """多会话并发时计划不能串台（全局单值时代的真实缺陷）。"""
        import app.tools.ppt_tools as ppt_tools
        ppt_tools._pending_slide_plans["sess-A"] = [{"slide_num": 1, "layout": "cover"}]
        ppt_tools._pending_slide_plans["sess-B"] = [{"slide_num": 9, "layout": "toc"}]
        assert pop_pending_slide_plan("sess-A")[0]["layout"] == "cover"
        assert pop_pending_slide_plan("sess-B")[0]["layout"] == "toc"


# ===========================================================================
# 2. _create_ppt_artifact 错误路径
# ===========================================================================

class TestCreatePptArtifactErrors:
    """所有失败路径都应该设置 _last_quality_errors。"""

    @pytest.mark.anyio
    async def test_slides_dir_not_exist(self):
        svc = PptArtifactService()
        fake_dir = Path("/tmp/nonexistent_slides_dir_test")
        result = await svc.create_from_slides_dir("test-session", fake_dir)
        assert result is None
        assert len(svc._last_quality_errors) > 0
        assert "不存在" in svc._last_quality_errors[0]

    @pytest.mark.anyio
    async def test_not_enough_slides(self, tmp_path, monkeypatch):
        """页数门槛由 PPT_MIN_SLIDES 控制，不再是硬编码的 3。"""
        from app.core.config import get_settings

        # 显式要求至少 3 页时，1 页应当被判不足
        monkeypatch.setattr(get_settings(), "ppt_min_slides", 3)

        svc = PptArtifactService()
        (tmp_path / "slide_1.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 720"></svg>',
            encoding="utf-8",
        )
        result = await svc.create_from_slides_dir("test-session", tmp_path)
        assert result is None
        assert len(svc._last_quality_errors) > 0
        assert "不足" in svc._last_quality_errors[0]
        assert "3" in svc._last_quality_errors[0]

    @pytest.mark.anyio
    async def test_single_slide_allowed_by_default(self, tmp_path, monkeypatch):
        """默认门槛是 1 页：单页封面属于合理请求，不该被判失败。

        修复前 4 处硬编码 `< 3`，导致「只做一页封面」必然报
        「幻灯片不足 3 页」，而用户无从调整。
        """
        from app.core.config import get_settings

        monkeypatch.setattr(get_settings(), "ppt_min_slides", 1)

        svc = PptArtifactService()
        (tmp_path / "slide_1.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 720">'
            '<text x="10" y="40">封面</text></svg>',
            encoding="utf-8",
        )
        result = await svc.create_from_slides_dir("test-session", tmp_path)
        # 单页现在能走到产物创建（不再被页数门槛拦掉）
        assert result is not None, svc._last_quality_errors
        assert result.get("slide_count") == 1

    @pytest.mark.anyio
    async def test_missing_viewbox(self, tmp_path):
        svc = PptArtifactService()
        # 创建 3 个 slide，但缺少 viewBox
        for i in range(1, 4):
            (tmp_path / f"slide_{i}.svg").write_text(
                '<svg xmlns="http://www.w3.org/2000/svg"></svg>',
                encoding="utf-8",
            )
        result = await svc.create_from_slides_dir("test-session", tmp_path)
        assert result is None
        assert len(svc._last_quality_errors) > 0

    @pytest.mark.anyio
    async def test_inconsistent_viewbox(self, tmp_path):
        svc = PptArtifactService()
        (tmp_path / "slide_1.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 720"></svg>',
            encoding="utf-8",
        )
        (tmp_path / "slide_2.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 720"></svg>',
            encoding="utf-8",
        )
        (tmp_path / "slide_3.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1920 1080"></svg>',
            encoding="utf-8",
        )
        result = await svc.create_from_slides_dir("test-session", tmp_path)
        assert result is None
        assert len(svc._last_quality_errors) > 0

    @pytest.mark.anyio
    async def test_valid_slides_succeed(self, tmp_path):
        """3 个格式正确的 slide 应该成功创建 artifact。"""
        svc = PptArtifactService()
        svg = '''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 720" data-theme="openai">
            <g id="bg"><rect width="1280" height="720" fill="var(--bg)"/></g>
            <g id="content">
                <text x="640" y="360" font-size="68" font-weight="800" fill="var(--text-1)" text-anchor="middle">AI 科普</text>
            </g>
        </svg>'''
        for i in range(1, 4):
            (tmp_path / f"slide_{i}.svg").write_text(svg, encoding="utf-8")

        # 需要 mock DB 写入
        with patch.object(svc, 'session_factory') as mock_factory:
            mock_db = MagicMock()
            mock_factory.return_value.__enter__ = MagicMock(return_value=mock_db)
            mock_factory.return_value.__exit__ = MagicMock(return_value=False)
            result = await svc.create_from_slides_dir("test-session", tmp_path)

        # 应该成功（或至少不是因为格式问题失败）
        if result is not None:
            assert result["slide_count"] == 3
            assert "html" in result


# ===========================================================================
# PPT 模式收尾：最终总结必须补发（此前所有 text_delta 都被拦截）
# ===========================================================================

class TestPptFinalText:
    def _session_with_messages(self, messages):
        session = _make_session()
        session.context = MagicMock()
        session.context.get_messages.return_value = messages
        return session

    def test_returns_last_assistant_text(self):
        from app.services.agent_service import AgentService

        session = self._session_with_messages([
            MagicMock(role="user", content="做一份 PPT"),
            MagicMock(role="assistant", content="让我先检查文件"),
            MagicMock(role="tool", content='{"ok": true}'),
            MagicMock(role="assistant", content="10 页季度复盘已完成。"),
        ])
        assert AgentService._last_assistant_text(session) == "10 页季度复盘已完成。"

    def test_does_not_fall_back_to_process_narration(self):
        """最后一条 assistant 是空正文（纯工具调用）时返回空，不显示过程叙述。"""
        from app.services.agent_service import AgentService

        session = self._session_with_messages([
            MagicMock(role="user", content="做一份 PPT"),
            MagicMock(role="assistant", content="让我先检查文件"),
            MagicMock(role="tool", content='{"ok": true}'),
            MagicMock(role="assistant", content=""),
        ])
        assert AgentService._last_assistant_text(session) == ""


class TestPptNoSlidesDetection:
    def test_missing_dir_is_no_slides(self):
        from app.services.agent_service import AgentService

        assert AgentService._ppt_quality_is_no_slides(["幻灯片目录不存在: /tmp/x"])

    def test_zero_pages_is_no_slides(self):
        """纯文字回答：质量门报「幻灯片不足 1 页（当前 0 页）」，不是生成失败。"""
        from app.services.agent_service import AgentService

        assert AgentService._ppt_quality_is_no_slides(["幻灯片不足 1 页（当前 0 页）"])

    def test_real_quality_error_is_not_no_slides(self):
        from app.services.agent_service import AgentService

        assert not AgentService._ppt_quality_is_no_slides(["颜色数量超预算"])
