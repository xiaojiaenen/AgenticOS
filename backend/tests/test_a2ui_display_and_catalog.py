"""回归：A2UI 展示模式 + 组件目录注入（§7.3 / §7.2）。

## 展示模式

A2UI 协议只规定「画什么」，不规定「画在哪」。四种模式：
- `inline`：消息内嵌（默认）
- `carousel`：横向滑动卡片流（4–8 项并列候选）
- `fullscreen`：占满侧栏（复杂表单、仪表盘）
- `pip`：右下角悬浮（生成过程中的持续可见面板）

`display` 放在 `createSurface` 里（surface 的属性），A2UI 渲染器忽略
未知字段，所以加了不影响标准渲染。

## 组件目录注入

`catalog_prompt()` 此前**从未被调用** —— 模型知道"可以用卡片"，
但不知道 18 个组件的必填字段、id 引用规则、Button 的 action 写法。
"""
from __future__ import annotations

import inspect

import pytest

from app.services.a2ui import catalog_prompt
from app.services.a2ui.builder import (
    DEFAULT_DISPLAY_MODE,
    DISPLAY_MODES,
    create_surface,
    form_page,
    normalize_display_mode,
    simple_page,
)


class TestDisplayModeNormalization:
    def test_four_modes(self):
        assert DISPLAY_MODES == {"inline", "carousel", "fullscreen", "pip"}

    def test_default_is_inline(self):
        assert DEFAULT_DISPLAY_MODE == "inline"

    @pytest.mark.parametrize("mode", ["inline", "carousel", "fullscreen", "pip"])
    def test_known_modes_pass_through(self, mode):
        assert normalize_display_mode(mode) == mode

    @pytest.mark.parametrize("bad", [None, "", "unknown", "CAROUSEL_2", 42])
    def test_unknown_falls_back(self, bad):
        assert normalize_display_mode(bad) == "inline"

    def test_case_insensitive(self):
        assert normalize_display_mode("Carousel") == "carousel"
        assert normalize_display_mode("  FULLSCREEN  ") == "fullscreen"


class TestSurfaceCarriesDisplay:
    def test_non_default_mode_emitted(self):
        msg = create_surface("s1", display="carousel")
        assert msg["createSurface"]["display"] == "carousel"

    def test_default_mode_omitted(self):
        """默认值不下发：旧前端不认识该字段，少发一个字段少一分风险。"""
        msg = create_surface("s1")
        assert "display" not in msg["createSurface"]
        msg2 = create_surface("s1", display="inline")
        assert "display" not in msg2["createSurface"]

    def test_unknown_mode_not_emitted(self):
        msg = create_surface("s1", display="bogus")
        assert "display" not in msg["createSurface"]

    def test_standard_fields_intact(self):
        """加了 display 不能破坏 A2UI 协议必填字段。"""
        msg = create_surface("s1", display="pip")
        cs = msg["createSurface"]
        assert cs["surfaceId"] == "s1"
        assert "catalogId" in cs
        assert cs["sendDataModel"] is True
        assert msg["version"] == "v0.9"


class TestPageBuilders:
    def test_simple_page_propagates_display(self):
        msgs = simple_page("T", "B", display="fullscreen")
        assert msgs[0]["createSurface"]["display"] == "fullscreen"

    def test_form_page_propagates_display(self):
        msgs = form_page(
            "T",
            [{"id": "name", "label": "姓名", "type": "text"}],
            display="carousel",
        )
        assert msgs[0]["createSurface"]["display"] == "carousel"

    def test_default_pages_omit_display(self):
        assert "display" not in simple_page("T", "B")[0]["createSurface"]
        assert (
            "display"
            not in form_page("T", [{"id": "a", "label": "A", "type": "text"}])[0][
                "createSurface"
            ]
        )


class TestToolExposesDisplay:
    def test_render_ui_has_display_param(self):
        import app.services.a2ui as a2

        src = inspect.getsource(a2)
        # render_ui 签名里必须有 display
        idx = src.find("async def render_ui(")
        assert idx > -1
        sig_block = src[idx : idx + 400]
        assert "display: str" in sig_block

    def test_render_form_has_display_param(self):
        import app.services.a2ui as a2

        src = inspect.getsource(a2)
        idx = src.find("async def render_form(")
        assert idx > -1
        sig_block = src[idx : idx + 400]
        assert "display: str" in sig_block

    def test_docstring_mentions_modes(self):
        import app.services.a2ui as a2

        src = inspect.getsource(a2)
        for mode in ("inline", "carousel", "fullscreen", "pip"):
            assert mode in src, f"工具文档没提 {mode}"


class TestCatalogPromptWired:
    def test_catalog_prompt_non_empty(self):
        text = catalog_prompt()
        assert len(text) > 500
        assert "可用组件" in text

    def test_lists_all_components(self):
        from app.services.a2ui.catalog import COMPONENT_SPECS

        text = catalog_prompt()
        for name in COMPONENT_SPECS:
            assert name in text, f"目录漏了 {name}"

    def test_has_structure_rules(self):
        text = catalog_prompt()
        assert "结构规则" in text
        assert "root" in text
        assert "path" in text

    def test_factory_injects_it(self):
        """factory 必须真的把 catalog_prompt 塞进 system prompt。"""
        from pathlib import Path

        src = (
            Path(__file__).resolve().parents[1]
            / "app"
            / "services"
            / "agent"
            / "factory.py"
        ).read_text(encoding="utf-8")
        assert "catalog_prompt" in src
        assert "界面组件目录" in src

    def test_factory_gates_on_tool_availability(self):
        """工具被关掉后不该注入组件目录（避免教模型调不存在的工具）。"""
        from pathlib import Path

        src = (
            Path(__file__).resolve().parents[1]
            / "app"
            / "services"
            / "agent"
            / "factory.py"
        ).read_text(encoding="utf-8")
        idx = src.find("catalog_prompt")
        block = src[max(0, idx - 800) : idx + 400]
        assert "a2ui_available" in block
