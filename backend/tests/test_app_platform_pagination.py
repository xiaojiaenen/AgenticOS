"""回归：app_platform 列表分页必须下推 SQL 并返回真实 total（§5.3/§5.4）。

背景：`list_records` 此前
- 先 `limit(MAX_LIST_FETCH)` 全量拉行，
- 再在 Python 里 `rows[offset:offset+limit]` 切片，
- 只返回 list（没有 total）。

后果：客户端无法区分「没有更多数据」和「被截断」；
`offset > MAX_LIST_FETCH` 时静默返回空列表。

修法：返回 `(items, total)`；无条件时 `count(*)` + `limit/offset` 全在
库里做；有 JSON `where` 时过滤仍在 Python（方言差异），但返回过滤后的
真实 total。端点响应统一为 `{items, total, count, limit, offset}`。
"""
from __future__ import annotations

from pathlib import Path

SERVICE = (
    Path(__file__).resolve().parents[1]
    / "app"
    / "services"
    / "app_platform"
    / "service.py"
)
ENDPOINT = (
    Path(__file__).resolve().parents[1]
    / "app"
    / "api"
    / "v1"
    / "endpoints"
    / "app_platform.py"
)


def _code_only(p: Path) -> str:
    return "\n".join(
        line
        for line in p.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    )


def test_returns_items_and_total():
    """签名必须返回 tuple[list, int]。"""
    code = _code_only(SERVICE)
    idx = code.find("def list_records(")
    assert idx != -1
    # 取签名到 docstring 结束
    sig = code[idx : idx + 600]
    assert "tuple[list[dict[str, Any]], int]" in sig, (
        "未返回 (items, total) —— 客户端无法区分「没数据」和「被截断」"
    )


def test_count_pushed_to_sql():
    """无条件分支必须用 func.count() 而不是 len(rows)。"""
    code = _code_only(SERVICE)
    idx = code.find("def list_records(")
    block = code[idx : idx + 4000]
    assert "func.count()" in block, "计数未下推 SQL"
    assert ".offset(eff_offset).limit(eff_limit)" in block, "分页未下推 SQL"


def test_where_branch_returns_real_total():
    """有 where 时也必须返回过滤后的真实 total。"""
    code = _code_only(SERVICE)
    idx = code.find("if where:")
    assert idx != -1
    block = code[idx : idx + 1200]
    assert "total = len(rows)" in block, "where 分支未计算真实 total"
    assert "eff_offset" in block, "where 分支未应用 offset"


def test_no_python_full_slice():
    """不许再出现「全量拉取 + Python 切片」的写法（无条件分支）。"""
    code = _code_only(SERVICE)
    idx = code.find("def list_records(")
    block = code[idx : idx + 4000]
    # 无条件分支在 `if where:` 之后，检查它不含 rows[offset:...]
    after_where = block[block.find("# 无条件：计数与分页全部下推 SQL") :]
    assert "rows[offset" not in after_where
    assert "rows[eff_offset" not in after_where


def test_endpoint_exposes_total_and_window():
    """端点响应必须带 total / limit / offset（统一分页形态）。"""
    code = _code_only(ENDPOINT)
    idx = code.find("items, total = _service.list_records")
    assert idx != -1, "端点未解包新的 (items, total) 返回值"
    block = code[idx : idx + 1600]
    for key in ('"total": total', '"limit": limit', '"offset": offset'):
        assert key in block, f"响应缺少 {key}"


def test_endpoint_keeps_count_compat():
    """保留 count（本页条数），兼容既有调用方。"""
    code = _code_only(ENDPOINT)
    idx = code.find("items, total = _service.list_records")
    block = code[idx : idx + 1600]
    assert '"count": len(items)' in block
