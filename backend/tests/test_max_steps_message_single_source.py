"""回归：`MAX_STEPS_LIMIT_MESSAGE` 单一来源（§5.1）。

背景：此前有两份定义、文案不同：
- `native/async_sub_agent.py`：带 `{max_steps}` 占位 + 修复指引（engine 用这份）
- `factory.py`：纯文案、无占位（agent_service re-export 的是这份）

两条路径给模型的提示不一致。现在统一从 native 层导入。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "app" / "services" / "agent"


def test_single_definition():
    """全仓只能有一处**赋值**定义（其余是 import / re-export）。"""
    definitions = []
    for py in ROOT.rglob("*.py"):
        text = py.read_text(encoding="utf-8")
        for i, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            # 只看顶层赋值：MAX_STEPS_LIMIT_MESSAGE = ...
            if re.match(r"^MAX_STEPS_LIMIT_MESSAGE\s*=", stripped):
                definitions.append(f"{py.relative_to(ROOT)}:{i}")
    assert len(definitions) == 1, f"存在多处定义：{definitions}"


def test_factory_imports_from_native():
    """factory 必须从 native 层导入，而不是自己定义。"""
    src = (ROOT / "factory.py").read_text(encoding="utf-8")
    assert (
        "from app.services.agent.native.engine_messages import" in src
    ), "factory 未从 native 层导入"
    # 确认导入了这个名字
    idx = src.find("from app.services.agent.native.engine_messages import")
    assert "MAX_STEPS_LIMIT_MESSAGE" in src[idx : idx + 200]


def test_same_object():
    """运行时必须是同一个对象（不是两份内容相同的字符串）。"""
    from app.services.agent.factory import (
        MAX_STEPS_LIMIT_MESSAGE as factory_version,
    )
    from app.services.agent.native.engine_messages import (
        MAX_STEPS_LIMIT_MESSAGE as native_version,
    )

    assert factory_version is native_version, "仍是两份独立定义"


def test_message_has_placeholder_and_guidance():
    """统一后的文案必须带占位符与修复指引（信息更完整的那份）。"""
    from app.services.agent.native.engine_messages import MAX_STEPS_LIMIT_MESSAGE

    assert "{max_steps}" in MAX_STEPS_LIMIT_MESSAGE, "缺少步骤数占位符"
    assert "max_steps" in MAX_STEPS_LIMIT_MESSAGE


def test_message_formats_without_error():
    """带占位符的文案必须能安全 format。"""
    from app.services.agent.native.engine_messages import MAX_STEPS_LIMIT_MESSAGE

    out = MAX_STEPS_LIMIT_MESSAGE.format(max_steps=30)
    assert "30" in out
    assert "{" not in out
