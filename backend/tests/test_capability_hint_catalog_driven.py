"""回归：能力清单必须从 TOOL_CATALOG 自动派生（§8.10）。

背景：`_CAPABILITIES` 是手写的 6 类，只覆盖 PPT / 网站 / 部署 / 表格 /
文档 / 邮件 —— 完全不知道 `analyze_data`、生图、MCP 工具。
管理员新加一个工具，这份清单不会自动知道，模型也就不会被告知
「你可以做这件事」。

修法：从 `TOOL_CATALOG` 的 `label` 自动派生能力清单。新增工具只要在
catalog 里登记，提示词自动跟上。

**仍手写的部分**：`_CAPABILITY_AGENT`（哪个智能体拥有某能力）——
那是产品配置，无法从工具名推导。
"""
from __future__ import annotations

from pathlib import Path

from app.services.agent.capability_hint import (
    _HINTED_CAPABILITIES,
    _labels_from_catalog,
    build_capability_hint,
)


class TestCatalogDerived:
    def test_sub_tool_resolves_to_parent_label(self):
        """子工具名必须解析出**父条目**的 label。

        `search_knowledge_base` / `send_email` / `save_memory` 是独立注册的
        工具名，但在 catalog 里是父条目的 `sub_tools` 成员。只查顶层会
        让整个「知识库 / 邮件 / 记忆」大类从能力清单里消失。
        """
        assert _labels_from_catalog({"search_knowledge_base"}) == ["知识库"]
        assert _labels_from_catalog({"send_email"}) == ["邮件"]
        assert _labels_from_catalog({"save_memory"}) == ["记忆"]
        assert _labels_from_catalog({"load_skill"}) == ["技能调用"]

    def test_multiple_sub_tools_of_same_parent_dedup(self):
        """同一父条目的多个子工具只产出一个标签。"""
        labels = _labels_from_catalog(
            {"search_knowledge_base", "list_knowledge_bases", "read_wiki_page"}
        )
        assert labels == ["知识库"], labels

    def test_analyze_data_now_recognized(self):
        """`analyze_data` 旧清单完全没覆盖，现在必须出现。"""
        hint = build_capability_hint(
            registry_tool_names={"analyze_data"}, response_mode="general"
        )
        assert "数据分析" in hint, (
            "analyze_data 未被识别 —— 自动派生没生效"
        )

    def test_image_tools_recognized(self):
        """生图/搜图工具旧清单也没覆盖。"""
        hint = build_capability_hint(
            registry_tool_names={"search_images"}, response_mode="general"
        )
        assert "图片" in hint

    def test_new_catalog_entry_automatically_appears(self, monkeypatch):
        """新增一个 catalog 条目 → 提示词自动包含它（无需改代码）。"""
        from app.services import tool_config_service

        monkeypatch.setitem(
            tool_config_service.TOOL_CATALOG,
            "brand_new_tool",
            {"label": "量子计算工具", "description": "测试用"},
        )
        hint = build_capability_hint(
            registry_tool_names={"brand_new_tool"}, response_mode="general"
        )
        assert "量子计算" in hint, "新增 catalog 条目没有自动出现在提示词里"

    def test_noise_tools_excluded(self):
        """calc / time / file 每个智能体都有，列出来是噪声。"""
        labels = _labels_from_catalog({"calc", "time", "file", "analyze_data"})
        assert "数据分析" in labels
        assert len(labels) == 1, f"噪声工具未被过滤：{labels}"

    def test_labels_deduplicated(self):
        """多个工具共用一个 label 时只出现一次。"""
        labels = _labels_from_catalog(
            {"create_document", "read_document", "build_document"}
        )
        # 至少去重生效（不出现完全重复的字符串）
        assert len(labels) == len(set(labels))

    def test_unknown_tool_skipped(self):
        """catalog 里没有的工具跳过（无 label 可用），不报错。"""
        labels = _labels_from_catalog({"totally_unknown_xyz"})
        assert labels == []

    def test_tool_suffix_stripped(self):
        """「文件工具」→「文件」，读起来更自然。"""
        labels = _labels_from_catalog({"calc"})  # calc 是噪声，被过滤
        assert labels == []
        # 用非噪声工具验证后缀剥离
        labels2 = _labels_from_catalog({"search_images"})
        assert all(not lb.endswith("工具") for lb in labels2), labels2


class TestHintedCapabilitiesStillManual:
    """「该切换到哪个智能体」仍手写 —— 那是产品配置。"""

    def test_hinted_capabilities_unchanged(self):
        expected = {
            "生成/修改 PPT 幻灯片",
            "生成网站",
            "部署网站",
            "编辑电子表格",
            "编辑文档",
            "收发邮件",
        }
        assert set(_HINTED_CAPABILITIES) == expected

    def test_missing_capability_suggests_switch(self):
        """没有 PPT 工具时必须建议切换（这是防 ToolNotFound 的核心）。"""
        hint = build_capability_hint(
            registry_tool_names={"calc"}, response_mode="general"
        )
        assert "PPT 设计师" in hint
        assert "不要尝试调用不存在的工具名" in hint

    def test_own_mode_does_not_suggest_itself(self):
        hint = build_capability_hint(
            registry_tool_names={"save_slide"}, response_mode="ppt"
        )
        assert "切换到「PPT 设计师」" not in hint


class TestOutputSanity:
    def test_empty_registry_returns_empty(self):
        assert build_capability_hint(registry_tool_names=set(), response_mode="general") == ""

    def test_long_list_truncated(self, monkeypatch):
        """catalog 派生可能很多，输出要截断避免提示词膨胀。"""
        from app.services import tool_config_service

        for i in range(30):
            monkeypatch.setitem(
                tool_config_service.TOOL_CATALOG,
                f"bulk_tool_{i}",
                {"label": f"批量能力{i:02d}"},
            )
        hint = build_capability_hint(
            registry_tool_names={f"bulk_tool_{i}" for i in range(30)},
            response_mode="general",
        )
        assert "等。" in hint, "长列表未截断"

    def test_catalog_import_failure_degrades_gracefully(self, monkeypatch):
        """catalog 导入失败不该让整轮对话中断。"""
        import sys

        # 模拟 tool_config_service 导入抛错
        monkeypatch.setitem(sys.modules, "app.services.tool_config_service", None)
        labels = _labels_from_catalog({"analyze_data"})
        assert labels == []


class TestSourceNoHandwrittenList:
    def test_no_hardcoded_capability_dict(self):
        """源码级：旧的 `_CAPABILITIES` 手写字典必须已删除。"""
        import re

        src = (
            Path(__file__).resolve().parents[1]
            / "app"
            / "services"
            / "agent"
            / "capability_hint.py"
        ).read_text(encoding="utf-8")
        # 精确匹配 `_CAPABILITIES:`（避免误匹配 `_HINTED_CAPABILITIES:`）
        assert re.search(r"^_CAPABILITIES\s*:", src, re.M) is None, (
            "旧的 `_CAPABILITIES` 手写字典还在 —— 自动派生没生效"
        )

    def test_uses_catalog(self):
        src = (
            Path(__file__).resolve().parents[1]
            / "app"
            / "services"
            / "agent"
            / "capability_hint.py"
        ).read_text(encoding="utf-8")
        assert "TOOL_CATALOG" in src
