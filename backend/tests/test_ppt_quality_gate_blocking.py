"""回归：质量门的 error 必须默认阻断（P0-10）。

背景（2026-12-04）：`ppt_artifact_service` 曾用子串白名单挑 critical：

    _CRITICAL_KEYWORDS = ["forbidden element", "viewBox mismatch", ...]
    if any(kw.lower() in err.lower() for kw in _CRITICAL_KEYWORDS):

但 checker 的 forbidden 报错文案是
`"Detected forbidden <script> element (...)"` —— 中间隔着 `<script>`，
没有字面量 `"forbidden element"`。结果是 `<script>` / `<style>` /
`<foreignObject>` / 事件属性**全部降级为 warning 并照常建产物**。

现在改为默认阻断：只有明确可降级的噪声（字号建议等）才降级。
本测试锁死"安全检查类 error 一定会进 critical"。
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


def _artifact_source() -> str:
    return SOURCE.read_text(encoding="utf-8")


def test_no_keyword_whitelist_for_critical():
    """不许再出现「用关键词白名单挑 critical」的写法。"""
    # 只看代码行，忽略注释与 docstring —— 注释里会引用这个历史名字做说明
    code_lines = [
        line
        for line in _artifact_source().splitlines()
        if not line.lstrip().startswith("#")
    ]
    code = "\n".join(code_lines)
    assert "_CRITICAL_KEYWORDS" not in code, (
        "又出现了关键词白名单挑 critical 的写法 —— "
        "checker 的报错文案一变，安全项就会静默降级"
    )


def test_default_blocking_policy_present():
    """必须存在「默认阻断 + 明确降级清单」的策略。"""
    src = _artifact_source()
    assert "_DOWNGRADEABLE_ERROR_PATTERNS" in src
    # 降级清单必须很小（只放排版建议），不能塞进安全检查
    block = re.search(
        r"_DOWNGRADEABLE_ERROR_PATTERNS\s*=\s*\((.*?)\)",
        src,
        re.DOTALL,
    )
    assert block, "降级清单格式不符合预期"
    entries = [
        line.strip().strip('",')
        for line in block.group(1).splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    entries = [e for e in entries if e]
    assert len(entries) <= 3, f"降级清单过长（{entries}），安全项可能被误放行"
    for entry in entries:
        assert not any(
            bad in entry.lower()
            for bad in ("script", "style", "foreignobject", "mask", "animate", "event")
        ), f"降级清单里混进了安全项：{entry}"


def test_forbidden_elements_are_errors_not_warnings():
    """checker 侧：<script> 与事件属性必须进 errors（不是 warnings）。"""
    from app.services.ppt.svg_quality_checker import SVGQualityChecker

    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        bad = Path(tmp) / "bad.svg"
        bad.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 720" '
            'width="1280" height="720"><script>alert(1)</script>'
            '<rect x="0" y="0" width="10" height="10" onclick="alert(2)"/></svg>',
            encoding="utf-8",
        )
        result = SVGQualityChecker().check_file(str(bad), "ppt169")
        joined = " ".join(result.get("errors", [])).lower()
        assert "script" in joined, f"<script> 未进 errors：{result.get('errors')}"
        assert "event" in joined, f"事件属性未进 errors：{result.get('errors')}"
