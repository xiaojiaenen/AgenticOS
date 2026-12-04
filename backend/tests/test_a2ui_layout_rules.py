"""回归：A2UI 卡片版式约束（对标 ChatGPT UI guidelines）。

背景（2026-12-04，方案 §7.5）：
插件 UI 规范强调"一张卡最多 2 个主动作、自包含、不做深层导航"。
此前 catalog.py 只校验结构合法性（组件名/id/引用/环），对版式零约束 ——
模型可以在一张卡里塞 8 个按钮，用户面对"按钮墙"。

现在 validate_components 末尾做版式校验，违规抛带
``code``/``element``/``fix`` 的 A2uiValidationError（生成期 lint 可回给模型就地修）。

**克制**：只拦明确违规（主按钮 > 2 / 组件 > 40），不禁 Tabs 等合法组件。
"""

from __future__ import annotations

import pytest

from app.services.a2ui.catalog import (
    A2uiValidationError,
    validate_components,
    validate_display_layout,
)


def _surface(n_buttons: int, *, variant: str = "default") -> list[dict]:
    """构造一个 root Column + N 个 Button 的界面。"""
    comps = [
        {"id": "root", "component": "Column", "children": [f"b{i}" for i in range(n_buttons)]},
    ]
    for i in range(n_buttons):
        comps.append({
            "id": f"b{i}",
            "component": "Button",
            "child": f"t{i}",
            "action": {"event": {"name": "click"}},
            "variant": variant,
        })
        comps.append({"id": f"t{i}", "component": "Text", "text": f"按钮 {i}"})
    return comps


def test_two_primary_buttons_allowed():
    validate_display_layout(_surface(2))
    validate_components(_surface(2))  # 端到端也过


def test_three_primary_buttons_rejected_with_structured_code():
    with pytest.raises(A2uiValidationError) as exc:
        validate_components(_surface(3))
    assert exc.value.code == "TOO_MANY_PRIMARY_ACTIONS"
    assert exc.value.element == "root"
    assert "1 个主" in exc.value.fix
    d = exc.value.to_dict()
    assert d["code"] == "TOO_MANY_PRIMARY_ACTIONS"
    assert d["message"]


def test_borderless_buttons_not_counted_as_primary():
    # 次操作（borderless）不算主动作，6 个也放行
    validate_display_layout(_surface(6, variant="borderless"))


def test_too_many_components_rejected():
    # 用纯 Text 组件构造（避免先触发按钮数约束）
    comps = [
        {"id": "root", "component": "Column", "children": [f"t{i}" for i in range(45)]},
    ] + [
        {"id": f"t{i}", "component": "Text", "text": f"行 {i}"}
        for i in range(45)
    ]
    with pytest.raises(A2uiValidationError) as exc:
        validate_display_layout(comps)
    assert exc.value.code == "TOO_MANY_COMPONENTS"
    assert exc.value.element == "root"


def test_tabs_still_allowed():
    """克制：不因'卡内不放 tab'的教条禁掉合法的 Tabs 组件。"""
    comps = [
        {"id": "root", "component": "Tabs", "tabs": [
            {"title": "一", "content": "t1"},
            {"title": "二", "content": "t2"},
        ]},
        {"id": "t1", "component": "Text", "text": "A"},
        {"id": "t2", "component": "Text", "text": "B"},
    ]
    validate_components(comps)
