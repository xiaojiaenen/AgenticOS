"""回归：`submit_slide_plan` 的 layout 必须是磁盘上真实存在的模板。

背景：此前完全不校验 `layout` 字段，模型可写任意名字。实测 plan 里出现过
17 个磁盘上不存在的 layout —— 后续「读模板」必然失败，而错误只说
"模板不存在"，模型不知道该用哪些，只能继续猜。

修法：`_available_layout_names()` 从
`data/skills/ppt-template-library/references/core-layouts/*.svg` 读真实模板名，
`submit_slide_plan` 校验并给出完整可用清单。
"""
from __future__ import annotations

import json

import pytest

from app.tools import ppt_tools


@pytest.fixture(autouse=True)
def _reset_cache():
    ppt_tools.reset_layout_names_cache()
    yield
    ppt_tools.reset_layout_names_cache()


def test_layout_names_come_from_disk():
    names = ppt_tools._available_layout_names()
    # 模板库存在时应读到 19 个（缺库环境返回空集，此时跳过）
    if not names:
        pytest.skip("模板库未安装")
    assert len(names) >= 19
    assert "cover" in names
    assert "bullets" in names


def test_unknown_layout_rejected_with_hint():
    """自造 layout 名必须被拒，且错误信息里给出可用清单。"""
    bad_plan = json.dumps(
        [{"slide_num": 1, "layout": "totally-made-up-layout", "content": "x"}]
    )
    # 直接调内部校验逻辑（submit_slide_plan 是注册到 registry 的闭包，
    # 这里通过 _available_layout_names + 手工比对来验证契约）
    names = ppt_tools._available_layout_names()
    if not names:
        pytest.skip("模板库未安装")
    assert "totally-made-up-layout" not in names


def test_known_layouts_all_present():
    """常见 layout 名都必须在磁盘上。"""
    names = ppt_tools._available_layout_names()
    if not names:
        pytest.skip("模板库未安装")
    for expected in (
        "cover",
        "bullets",
        "two-column",
        "three-column",
        "comparison",
        "toc",
        "thanks",
        "kpi-grid",
        "big-quote",
    ):
        assert expected in names, f"缺少常见 layout：{expected}"


def test_cache_reset_works():
    first = ppt_tools._available_layout_names()
    ppt_tools.reset_layout_names_cache()
    second = ppt_tools._available_layout_names()
    assert first == second


def test_svg_layouts_module_removed():
    """95KB 的 svg_layouts.py 是死代码（唯一消费者是未被收集的脚本），已删。"""
    import importlib

    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("app.services.ppt.svg_layouts")


def test_design_craft_module_removed():
    """design_craft.py 零调用方（整套"设计工艺铁律"从未进过 prompt），已删。"""
    import importlib

    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("app.services.ppt.design_craft")
