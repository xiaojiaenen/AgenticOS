"""回归：外部系统预设 seed 不得覆盖管理员配置（§5.1）。

背景：旧逻辑每次启动把该 API 的参数**整批删除**再按预设重建：
    db.query(ExternalApiParamModel).filter(...api_id == api.id).delete()
    for p in api_def.get("params", []): db.add(...)

后果：管理员在后台手动加的参数、改过的 default_value / required /
description，每次重启都被静默抹回预设值。这是"幂等 seed"最危险的形态
—— 看起来幂等，实际是"每次启动覆盖用户配置"。

修法：只做**补缺** —— 预设里有、库里没有的参数才插入；已存在的一律不动。
"""
from __future__ import annotations

from pathlib import Path

SOURCE = (
    Path(__file__).resolve().parents[1]
    / "app"
    / "services"
    / "external_systems"
    / "presets.py"
)


def _code_only() -> str:
    lines = [
        line
        for line in SOURCE.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    ]
    return "\n".join(lines)


def test_no_delete_all_params_on_seed():
    """不许再出现「按 api_id 删光参数」的写法。"""
    code = _code_only()
    # 允许的 delete 只有真正需要清理孤儿记录的场景；参数表上的整批 delete
    # 是覆盖用户配置的元凶。
    forbidden = [
        "db.query(ExternalApiParamModel).filter(ExternalApiParamModel.api_id == api.id).delete()",
    ]
    for pattern in forbidden:
        assert pattern not in code, (
            "又在 seed 里删光参数了 —— 管理员配置会被每次启动覆盖"
        )


def test_seed_uses_existing_names_check():
    """必须先用已有参数名做差集，只补缺。"""
    code = _code_only()
    assert "existing_names" in code, "缺少已有参数名集合"
    assert "if p[\"name\"] in existing_names:" in code or "in existing_names" in code


def test_seed_only_inserts_new_params():
    """补缺逻辑里必须有 continue（已存在就跳过）。"""
    code = _code_only()
    idx = code.find("existing_names")
    assert idx != -1
    block = code[idx : idx + 1200]
    assert "continue" in block, "已存在的参数没有被跳过"
