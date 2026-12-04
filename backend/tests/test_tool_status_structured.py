"""回归：工具失败判定必须优先用结构化 `ToolMessage.status`（§8.9）。

背景：`_parse_tool_status` 此前完全不看 `ToolMessage.status`，只靠
**英文文本匹配**（`_TOOL_ERROR_TEXT_MARKERS`：`"error invoking tool"` /
`"field required"` / `"validation error"` …）。上游 SDK 升级或换 provider
改了文案，判定立刻失效 —— 失败工具被落库成 success（刷新后前端显示
绿色「已完成」）。

同时 `orchestrator._status_from_tool_output` 是**第二份实现**，口径还不同
（只有 `ok:false`，没有文本匹配）→ 同一次失败在实时流与历史里状态不一致。

修法：
1. `_parse_tool_status(content, status=None)`：`status == "error"` 直接判失败
2. 文本匹配降级为**兜底**（适配层还没统一设 status）
3. `orchestrator._status_from_tool_output` **委托**给引擎的单一实现
"""
from __future__ import annotations

import inspect
from pathlib import Path

import pytest

from app.services.agent.langgraph_engine.engine import LangGraphAgent
from app.services.agent.orchestrator import StreamOrchestrator


class TestStructuredStatusPriority:
    def test_status_error_wins_over_benign_content(self):
        """`status="error"` 必须压过「内容看起来正常」。

        这是最关键的一条：结构化信号是权威，不该被内容形态推翻。
        """
        assert (
            LangGraphAgent._parse_tool_status("一切正常的结果", "error") == "error"
        )

    def test_status_success_falls_through_to_content(self):
        """`status="success"` 时仍按内容判定（ok:false 要能识别）。"""
        assert (
            LangGraphAgent._parse_tool_status('{"ok": false}', "success") == "error"
        )

    def test_status_none_uses_content(self):
        assert LangGraphAgent._parse_tool_status('{"ok": false}') == "error"
        assert LangGraphAgent._parse_tool_status('{"ok": true}') == "success"

    def test_unknown_status_value_ignored(self):
        """未知 status 值不误判（只有明确的 "error" 才短路）。"""
        assert LangGraphAgent._parse_tool_status("普通文本", "weird") == "success"


class TestTextMarkerFallback:
    @pytest.mark.parametrize(
        "text",
        [
            "Error invoking tool foo",
            "tool invocation error: x",
            "Validation error: field required",
            "Tool not found: bar",
        ],
    )
    def test_text_markers_still_work(self, text):
        """适配层还没统一设 status，文本兜底必须保留。"""
        assert LangGraphAgent._parse_tool_status(text) == "error"

    def test_case_insensitive(self):
        assert LangGraphAgent._parse_tool_status("ERROR INVOKING TOOL") == "error"

    def test_normal_text_is_success(self):
        assert LangGraphAgent._parse_tool_status("普通文本结果") == "success"


class TestOrchestratorDelegates:
    def test_orchestrator_delegates_to_engine(self):
        """orchestrator 不能再有自己的判定实现（口径会漂移）。"""
        src = inspect.getsource(StreamOrchestrator._status_from_tool_output)
        assert "_parse_tool_status" in src, "未委托给引擎的单一实现"

    def test_orchestrator_matches_engine(self):
        """两者结果必须完全一致。"""
        for content in (
            '{"ok": false}',
            '{"ok": true}',
            "Error invoking tool x",
            "Validation error",
            "普通文本",
            "",
        ):
            assert StreamOrchestrator._status_from_tool_output(
                content
            ) == LangGraphAgent._parse_tool_status(content), (
                f"口径不一致：{content!r}"
            )

    def test_no_duplicate_json_logic(self):
        """源码级：orchestrator 里不该再有 json.loads + ok 判断的重复逻辑。"""
        src = inspect.getsource(StreamOrchestrator._status_from_tool_output)
        code = "\n".join(
            line for line in src.splitlines() if not line.lstrip().startswith("#")
        )
        # docstring 里提到 json 可以，但代码里不该有 json.loads
        assert "json.loads" not in code


class TestCallSitesPassStatus:
    def test_engine_passes_status_at_both_sites(self):
        """两处调用点都必须把 message.status 传进去。"""
        src = (
            Path(__file__).resolve().parents[1]
            / "app"
            / "services"
            / "agent"
            / "langgraph_engine"
            / "engine.py"
        ).read_text(encoding="utf-8")
        # 统计传了 status 的调用
        assert src.count('getattr(message, "status", None)') >= 1
        assert src.count('getattr(msg, "status", None)') >= 1
