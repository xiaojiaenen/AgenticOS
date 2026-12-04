"""回归：pandas 沙箱的 while 无界循环拦截（P1-15）。

背景：`exec` 在线程池里跑，无法硬超时 kill，所以必须在 AST 静态检查阶段
把可能无界的 while 挡掉。此前只拦**字面真值**（`while True` / `while 1`），
于是：
    flag = True
    while flag:
        ...
直接绕过 —— 而这恰恰是模型写重试循环时最自然的写法。

现在收紧为：while 条件必须是**有界比较**（Compare）或**组合条件**（BoolOp）。
裸名字、属性访问、函数调用一律拒绝。
"""
from __future__ import annotations

import pytest

from app.tools.dataframe_tools import CodeRejected, _validate_code


class TestWhileLoopBounding:
    def test_literal_true_rejected(self):
        for code in ("while True:\n    pass", "while 1:\n    pass"):
            with pytest.raises(CodeRejected):
                _validate_code(code)

    def test_bare_name_condition_rejected(self):
        """`flag = True; while flag:` 曾是绕过路径。"""
        code = "flag = True\nwhile flag:\n    pass"
        with pytest.raises(CodeRejected) as exc:
            _validate_code(code)
        assert "Name" in str(exc.value) or "while" in str(exc.value)

    def test_attribute_condition_rejected(self):
        code = "while obj.ok:\n    pass"
        with pytest.raises(CodeRejected):
            _validate_code(code)

    def test_call_condition_rejected(self):
        code = "while check():\n    pass"
        with pytest.raises(CodeRejected):
            _validate_code(code)

    def test_bounded_compare_allowed(self):
        """有界循环必须可用（模型常用它做分批处理）。"""
        code = "i = 0\nwhile i < 10:\n    i = i + 1"
        _validate_code(code)  # 不抛即通过

    def test_membership_test_allowed(self):
        code = "items = [1, 2]\nwhile items:\n    pass"
        # `while items:` 是裸名字 → 拒绝（成员测试要用 `x in items`）
        with pytest.raises(CodeRejected):
            _validate_code(code)

        code_ok = "items = [1, 2]\nwhile 1 in items:\n    pass"
        _validate_code(code_ok)

    def test_boolean_combination_allowed(self):
        code = "i = 0\nj = 0\nwhile i < 10 and j < 5:\n    i = i + 1"
        _validate_code(code)

    def test_for_loop_unaffected(self):
        """for 遍历 DataFrame 完全不受影响。"""
        code = "for i in range(10):\n    x = i"
        _validate_code(code)
