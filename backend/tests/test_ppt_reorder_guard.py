"""回归：`reorder` 不完整顺序不得丢页（P1-19）。

背景：旧实现
    for sn in new_order: read_svg(sn)      # 只读列出的页
    for f in slides_dir.glob("slide_*"): f.unlink()   # 删光
    for i, sn in enumerate(new_order, 1): write_svg(i, ...)  # 写回

`new_order=[2, 1]` 在有 5 页时会把 3/4/5 **永久删除**（数据丢失）。
现在要求 new_order 必须覆盖全部现有页，否则跳过并报错。
"""
from __future__ import annotations




def _guard(existing: list[int], new_order: list) -> str | None:
    """复刻 ppt_tools 里的守卫逻辑，返回错误消息或 None。"""
    requested = [int(x) for x in new_order if str(x).isdigit()]
    duplicates = sorted({n for n in requested if requested.count(n) > 1})
    if duplicates:
        return f"重复页号 {duplicates}"
    missing = [n for n in existing if n not in requested]
    if missing:
        return f"缺少 {missing}"
    extra = sorted(set(requested) - set(existing))
    if extra:
        return f"不存在的页 {extra}"
    return None


class TestReorderGuard:
    def test_complete_permutation_allowed(self):
        assert _guard([1, 2, 3], [3, 1, 2]) is None

    def test_identity_allowed(self):
        assert _guard([1, 2, 3], [1, 2, 3]) is None

    def test_incomplete_order_rejected(self):
        """[2, 1] 在有 5 页时必须拒绝（否则 3/4/5 被删）。"""
        err = _guard([1, 2, 3, 4, 5], [2, 1])
        assert err is not None
        assert "缺少" in err

    def test_duplicates_rejected(self):
        err = _guard([1, 2, 3], [1, 1, 2])
        assert err is not None
        assert "重复" in err

    def test_nonexistent_page_rejected(self):
        err = _guard([1, 2, 3], [1, 2, 3, 9])
        assert err is not None
        assert "不存在" in err

    def test_string_numbers_accepted(self):
        """模型可能传字符串页号。"""
        assert _guard([1, 2], ["2", "1"]) is None


def test_source_has_guard():
    """源码级：reorder 分支必须有覆盖检查，且检查在 unlink 之前。"""
    from pathlib import Path

    src = (
        Path(__file__).resolve().parents[1]
        / "app"
        / "tools"
        / "ppt_tools.py"
    ).read_text(encoding="utf-8")
    idx = src.find('elif action == "reorder"')
    assert idx != -1
    # 只取到下一个 elif 分支为止（否则会找到 swap/delete 分支里的 unlink）
    next_branch = src.find('elif action ==', idx + 10)
    block = src[idx:next_branch] if next_branch != -1 else src[idx:]
    # 去掉注释行（注释里会引用旧实现的 `f.unlink()` 做说明）
    code_block = "\n".join(
        line for line in block.splitlines() if not line.lstrip().startswith("#")
    )
    guard_pos = code_block.find("未覆盖全部页面")
    unlink_pos = code_block.find(".unlink()")
    assert guard_pos != -1, "缺少覆盖检查"
    assert unlink_pos != -1
    assert guard_pos < unlink_pos, "覆盖检查必须在删除之前"
