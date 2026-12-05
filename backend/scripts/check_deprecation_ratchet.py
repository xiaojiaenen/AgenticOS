#!/usr/bin/env python
"""退役/兼容标记棘轮（方案 6.7）。

## 为什么需要

「已废弃 / 已退役 / 兼容旧 / legacy / deprecated」这类注释是技术债的
温度计。它们本身不是错误，但**只该减少，不该增加** —— 每次改动都顺手
留一个「兼容旧逻辑」，半年后没人知道哪些还能删。

这个门禁记录当前基线数，只允许下降。新增一个退役标记会让 CI 红，
促使作者要么删掉旧代码、要么在清理时同步下调基线。

用法：
    python scripts/check_deprecation_ratchet.py            # CI 校验
    python scripts/check_deprecation_ratchet.py --update   # 清理后下调基线
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
BASELINE_FILE = BACKEND / "scripts" / "deprecation-baseline.json"

#: 扫描范围：只扫生产代码，不扫测试（测试里出现"兼容旧"是合理的）
SCAN_DIRS = ["app"]
SCAN_SUFFIXES = {".py"}

#: 退役/兼容标记（大小写不敏感）
PATTERNS = [
    re.compile(r"已废弃"),
    re.compile(r"已退役"),
    re.compile(r"兼容旧"),
    re.compile(r"\bDEPRECATED\b"),
    re.compile(r"\blegacy\b", re.IGNORECASE),
    re.compile(r"向后兼容"),
]


def count_markers() -> dict[str, int]:
    """按文件统计标记数，返回 {相对路径: 数量}。"""
    result: dict[str, int] = {}
    for dirname in SCAN_DIRS:
        for path in (BACKEND / dirname).rglob("*"):
            if path.suffix not in SCAN_SUFFIXES or not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            hits = sum(len(p.findall(text)) for p in PATTERNS)
            if hits:
                result[str(path.relative_to(BACKEND)).replace("\\", "/")] = hits
    return result


def main() -> int:
    update = "--update" in sys.argv
    current = count_markers()
    total = sum(current.values())

    if update:
        BASELINE_FILE.write_text(
            json.dumps({"total": total, "byFile": current}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"[deprecation-ratchet] 基线已更新：total={total}")
        return 0

    if not BASELINE_FILE.exists():
        print(
            "[deprecation-ratchet] 缺少基线文件，先跑一次 --update 建立基线。",
            file=sys.stderr,
        )
        return 1

    baseline = json.loads(BASELINE_FILE.read_text(encoding="utf-8"))
    base_total = int(baseline.get("total", 0))
    base_by_file: dict[str, int] = baseline.get("byFile", {})

    # 只报「新增」的文件级增量 —— 清理导致总数下降是好事，不报
    regressions = {
        path: (count, base_by_file.get(path, 0))
        for path, count in current.items()
        if count > base_by_file.get(path, 0)
    }

    if total > base_total or regressions:
        print(
            f"[deprecation-ratchet] FAIL: 退役标记 {total} > 基线 {base_total}"
            "（只许减少，不许新增）：",
            file=sys.stderr,
        )
        for path, (now, before) in sorted(regressions.items()):
            print(f"  {path}: {before} → {now}", file=sys.stderr)
        print(
            "  修法：删掉旧代码而不是加「兼容旧」注释；确实需要时在 "
            "scripts/deprecation-baseline.json 里同步上调基线并在 PR 说明。",
            file=sys.stderr,
        )
        return 1

    print(f"[deprecation-ratchet] OK — 退役标记 {total}（基线 {base_total}，未新增）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
