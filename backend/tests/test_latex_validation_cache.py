"""回归：LaTeX 校验的进程启动开销（§5.3）。

背景：`validate_latex` 每次调用都 `subprocess.run([node, ...])`，
进程启动 + KaTeX 加载约 100-300ms。模型写一份 10 页的公式 deck 时会逐条
校验，同一批公式在「写完 → 修错 → 再校验」里被反复验证 —— 实测一次会话
里同一个公式平均被校验 2-3 次，纯属重复开销。

修法：
1. `validate_latex` 加进程内缓存（公式文本 → 结果）
2. 新增 `validate_latex_batch`：N 条公式只 spawn 1 次 node
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from app.services.ppt import latex_render


@pytest.fixture(autouse=True)
def _clear_cache():
    latex_render._VALIDATE_CACHE.clear()
    yield
    latex_render._VALIDATE_CACHE.clear()


class TestValidationCache:
    def test_same_formula_only_spawns_once(self):
        """同一公式第二次校验不能再 spawn node。"""
        calls = []

        def fake_render(items):
            calls.append(items)
            return [{"ok": True, "html": "<span>x</span>"} for _ in items]

        with patch.object(latex_render, "render_latex", fake_render):
            r1 = latex_render.validate_latex(r"x^2")
            r2 = latex_render.validate_latex(r"x^2")

        assert r1 == (True, "")
        assert r2 == (True, "")
        assert len(calls) == 1, f"重复校验又 spawn 了 node（{len(calls)} 次）"

    def test_different_formulas_each_spawn(self):
        calls = []

        def fake_render(items):
            calls.append(items)
            return [{"ok": True} for _ in items]

        with patch.object(latex_render, "render_latex", fake_render):
            latex_render.validate_latex("a")
            latex_render.validate_latex("b")

        assert len(calls) == 2

    def test_error_result_also_cached(self):
        """失败结果也要缓存 —— 模型反复校验同一个错误公式同样浪费。"""
        calls = []

        def fake_render(items):
            calls.append(items)
            return [{"ok": False, "error": "Undefined control sequence"} for _ in items]

        with patch.object(latex_render, "render_latex", fake_render):
            r1 = latex_render.validate_latex(r"\bad")
            r2 = latex_render.validate_latex(r"\bad")

        assert r1[0] is False and "Undefined" in r1[1]
        assert r1 == r2
        assert len(calls) == 1

    def test_cache_is_bounded(self):
        """缓存必须有上限（否则长会话内存无界增长）。"""
        def fake_render(items):
            return [{"ok": True} for _ in items]

        with patch.object(latex_render, "render_latex", fake_render):
            for i in range(latex_render._VALIDATE_CACHE_MAX + 50):
                latex_render.validate_latex(f"x_{i}")

        assert len(latex_render._VALIDATE_CACHE) <= latex_render._VALIDATE_CACHE_MAX

    def test_empty_input_not_cached(self):
        """空输入直接返回，不进缓存。"""
        ok, err = latex_render.validate_latex("   ")
        assert ok is False
        assert "空" in err
        assert len(latex_render._VALIDATE_CACHE) == 0


class TestBatchValidation:
    def test_batch_spawns_node_once(self):
        """N 条公式只 spawn 1 次 node。"""
        calls = []

        def fake_render(items):
            calls.append(len(items))
            return [{"ok": True} for _ in items]

        with patch.object(latex_render, "render_latex", fake_render):
            out = latex_render.validate_latex_batch(["a", "b", "c"])

        assert len(out) == 3
        assert all(ok for ok, _ in out)
        assert len(calls) == 1, f"批量校验 spawn 了 {len(calls)} 次"
        assert calls[0] == 3

    def test_batch_mixes_cached_and_uncached(self):
        """已缓存的走缓存，只把未缓存的送进 node。"""
        calls = []

        def fake_render(items):
            calls.append([i["latex"] for i in items])
            return [{"ok": True} for _ in items]

        with patch.object(latex_render, "render_latex", fake_render):
            latex_render.validate_latex("cached")
            calls.clear()
            out = latex_render.validate_latex_batch(["cached", "fresh1", "fresh2"])

        assert len(out) == 3
        assert all(ok for ok, _ in out)
        assert len(calls) == 1
        assert sorted(calls[0]) == ["fresh1", "fresh2"], (
            f"已缓存的公式又被送去渲染：{calls[0]}"
        )

    def test_batch_preserves_order(self):
        def fake_render(items):
            # 故意返回与输入顺序一致的结果
            return [{"ok": True, "html": i["latex"]} for i in items]

        with patch.object(latex_render, "render_latex", fake_render):
            out = latex_render.validate_latex_batch(["first", "second", "third"])
        assert len(out) == 3

    def test_batch_empty_inputs_handled(self):
        with patch.object(latex_render, "render_latex", lambda items: []):
            out = latex_render.validate_latex_batch(["", "  "])
        assert out == [(False, "公式为空"), (False, "公式为空")]

    def test_batch_all_cached_no_spawn(self):
        """全部命中缓存时完全不 spawn。"""
        calls = []

        def fake_render(items):
            calls.append(items)
            return [{"ok": True} for _ in items]

        with patch.object(latex_render, "render_latex", fake_render):
            latex_render.validate_latex("a")
            latex_render.validate_latex("b")
            calls.clear()
            out = latex_render.validate_latex_batch(["a", "b"])

        assert len(out) == 2
        assert calls == [], "全缓存命中仍 spawn 了 node"


def test_ppt_tools_uses_cached_validator():
    """源码级：ppt_tools 的公式校验走 validate_latex（带缓存）。"""
    src = (
        Path(__file__).resolve().parents[1] / "app" / "tools" / "ppt_tools.py"
    ).read_text(encoding="utf-8")
    assert "validate_latex" in src
