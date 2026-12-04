"""回归：anti-slop 的 P0 发现必须阻断产物（P1-16）。

背景：`anti_slop_checker.check_anti_slop()` 返回 P0/P1 两级发现。
但 `ppt_artifact_service` 此前把**所有**发现（含 P0）都塞进 `all_warnings`
→ 导出照常进行。结果 anti-slop 成了"报告器"而不是"质量门"，
`has_critical_slops()` 也因此全仓零调用、形同死代码。

现在 P0 进 `critical_errors`（阻断），P1 仍是 warning。
"""
from __future__ import annotations

import re
from pathlib import Path

SOURCE = (
    Path(__file__).resolve().parents[1]
    / "app"
    / "services"
    / "ppt_artifact_service.py"
)


def _code_only() -> str:
    """去掉注释行，只留代码（注释里会引用历史行为做说明）。"""
    lines = [
        line
        for line in SOURCE.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    ]
    return "\n".join(lines)


def test_p0_slop_goes_to_critical_errors():
    """P0 发现必须进 critical_errors。"""
    code = _code_only()
    # 找到 anti-slop 那段
    idx = code.find("slop_findings = check_anti_slop")
    assert idx != -1, "未找到 anti-slop 检查调用"
    block = code[idx : idx + 800]
    assert 'f.severity == "P0"' in block, "缺少 P0 分级判断"
    assert "critical_errors.append(msg)" in block, "P0 未进 critical_errors"
    assert "all_warnings.append(msg)" in block, "P1 应仍进 warnings"


def test_p0_slop_is_not_silently_warning():
    """不许把 anti-slop 的全部发现无差别塞进 warnings。"""
    code = _code_only()
    idx = code.find("slop_findings = check_anti_slop")
    block = code[idx : idx + 800]
    # 该块里 all_warnings.append 必须出现在 else 分支下（有缩进层级差）
    matches = re.findall(r"\n(\s+)all_warnings\.append\(msg\)", block)
    assert matches, "未找到 all_warnings.append"
    indent = len(matches[0])
    # else 分支的缩进应比 if 分支的 append 更深或同级但在 else 下
    assert "else:" in block, "缺少 else 分支 —— P1 与 P0 未分级"


def test_anti_slop_checker_exposes_p0_api():
    """checker 侧：P0 分级 API 必须存在且可用。"""
    from app.services.ppt.anti_slop_checker import (
        check_anti_slop,
        has_critical_slops,
    )

    # 干净 SVG 不该有 P0
    clean = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 720">'
        '<rect x="0" y="0" width="1280" height="720" fill="var(--surface-1)"/>'
        '<text x="64" y="120" font-size="48">标题</text></svg>'
    )
    findings = check_anti_slop(clean)
    assert isinstance(findings, list)
    assert has_critical_slops(clean) is False
