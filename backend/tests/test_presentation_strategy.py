"""回归：生成式 UI 的呈现策略必须注入 system prompt（§7）。

## 背景

A2UI 管道**本身完整**：
- 后端 `render_ui` / `simple_page` / `form_page` / `update_interface` 四个工具
- 18 个组件，`catalog_prompt()` 能生成组件说明
- 前端 `A2uiRenderer.tsx`（`@a2ui/web_core/v0_9`）
- SSE `a2ui` 事件 + 落库 `metadata.a2ui`

**但 `catalog_prompt()` 从未被调用** —— 模型不知道这套工具存在，
所以永远输出 Markdown 段落。这是"管道通了但不发生"。

## 修法

`presentation_strategy.py` 提供「内容特征 → 呈现形式」对照表，
factory 在组装 system prompt 时按**运行时实际注册的工具**注入：

- 工具被管理员关掉 → 策略里不提它（否则教模型调不存在的工具）
- 两个都没有 → 整体不注入
"""
from __future__ import annotations

from pathlib import Path

from app.services.agent.presentation_strategy import (
    PRESENTATION_STRATEGY,
    build_presentation_strategy,
)

FACTORY = (
    Path(__file__).resolve().parents[1] / "app" / "services" / "agent" / "factory.py"
).read_text(encoding="utf-8")


class TestStrategyContent:
    def test_has_selection_table(self):
        """必须是「内容特征 → 呈现形式」对照表，不是一堆禁令。"""
        assert "内容特征" in PRESENTATION_STRATEGY
        assert "呈现形式" in PRESENTATION_STRATEGY
        assert "|" in PRESENTATION_STRATEGY

    def test_covers_markdown_case(self):
        """纯叙述仍走 Markdown —— 不能逼模型什么都用卡片。"""
        assert "Markdown 文本" in PRESENTATION_STRATEGY

    def test_covers_card_case(self):
        assert "卡片组" in PRESENTATION_STRATEGY
        assert "render_ui" in PRESENTATION_STRATEGY

    def test_covers_chart_case(self):
        assert "render_chart" in PRESENTATION_STRATEGY
        assert "图表" in PRESENTATION_STRATEGY

    def test_has_layout_constraints(self):
        """卡片版式约束：最多 2 个主动作、无嵌套滚动、无深层导航。"""
        assert "最多 2 个主动作" in PRESENTATION_STRATEGY
        assert "嵌套滚动" in PRESENTATION_STRATEGY
        assert "深层导航" in PRESENTATION_STRATEGY

    def test_has_negative_cases(self):
        """明确说什么时候**不**用卡片 —— 防止过度使用。"""
        assert "什么时候**不**用卡片" in PRESENTATION_STRATEGY

    def test_has_decision_rule(self):
        """给一句可记的判断口诀，而不是让模型自己揣摩。"""
        assert "判断口诀" in PRESENTATION_STRATEGY


class TestAvailabilityTrimming:
    def test_all_available(self):
        s = build_presentation_strategy(a2ui_available=True, chart_available=True)
        assert "卡片组" in s
        assert "图表" in s
        assert "卡片版式约束" in s

    def test_no_chart_removes_chart_row(self):
        s = build_presentation_strategy(a2ui_available=True, chart_available=False)
        assert "卡片组" in s
        assert "render_chart" not in s

    def test_no_a2ui_removes_card_rows_and_sections(self):
        s = build_presentation_strategy(a2ui_available=False, chart_available=True)
        assert "卡片组" not in s
        assert "render_ui" not in s
        # 版式约束是卡片专用，一起裁掉
        assert "卡片版式约束" not in s
        # 图表行仍在
        assert "render_chart" in s

    def test_nothing_available_returns_empty(self):
        assert build_presentation_strategy(a2ui_available=False, chart_available=False) == ""

    def test_trimmed_never_mentions_unavailable_tools(self):
        """核心不变式：策略里不能提到不可用的工具名。"""
        for a2ui in (True, False):
            for chart in (True, False):
                s = build_presentation_strategy(
                    a2ui_available=a2ui, chart_available=chart
                )
                if not a2ui:
                    assert "render_ui" not in s
                    assert "form_page" not in s
                if not chart:
                    assert "render_chart" not in s


class TestFactoryWiring:
    def test_factory_calls_builder(self):
        assert "build_presentation_strategy(" in FACTORY

    def test_factory_checks_registered_tools(self):
        """必须按注册表判断可用性，不能硬编码 True。"""
        assert 'registered_names' in FACTORY
        assert '"render_ui"' in FACTORY or "'render_ui'" in FACTORY
        assert '"render_chart"' in FACTORY or "'render_chart'" in FACTORY

    def test_factory_appends_to_system_prompt(self):
        assert "system_prompt = f\"{system_prompt}" in FACTORY
