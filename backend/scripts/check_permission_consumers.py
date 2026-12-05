#!/usr/bin/env python
"""权限点「零消费」门禁（方案 6.6）。

## 为什么需要

权限矩阵最隐蔽的缺陷不是「没接权限」，而是**接了个假开关**：catalog 里
声明了 42 个权限点，某个点在矩阵里可勾选、可保存，但**没有任何端点
真正判定它** —— 管理员以为收权了，实际什么都没发生。

这个仓库历史上踩过两次：
- `user:role` 声明了但零消费 → 改角色/重置他人密码只校验 `user:edit`，
  等于任何能编辑用户的人都能提权到 superadmin（Round 21 修复）。
- 7 个 KB 类权限点曾经全部零消费（后来通过 `require_kb_access(
  permission_point=...)` 接入）。

## 判定口径

一个权限点算「已消费」只要在 `backend/app` 下以**任一**形式出现：
1. `require_perm("x:y")` / `require_any_perm("x:y", ...)`
2. `has_permission(db, user, "x:y")` / `permissions_for_user` 相关调用
3. `require_kb_access(..., permission_point="x:y")`（KB 行级判定的间接消费）
4. `has_capability("x:y")` 一类的服务层判定

**不扫测试目录**：测试里出现字符串不代表生产路径在用。

## 例外清单

确属「预留但暂未接」的点可以加进 `ALLOWLIST`，但必须写清原因与计划。
清单只许变短 —— 新增例外需要在 code review 里说明。

用法：
    python scripts/check_permission_consumers.py      # CI 校验
    python scripts/check_permission_consumers.py -v   # 打印全部点与消费数
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
CATALOG = BACKEND / "app" / "core" / "permission_catalog.py"
APP_DIR = BACKEND / "app"

#: 允许「已声明但暂未消费」的权限点。每条都必须有原因，且只许减少。
ALLOWLIST: dict[str, str] = {
    # 目前无 —— 42 个点全部有真实消费方。新增例外请在此写原因。
}

#: catalog 里提取权限点的模式（资源:动作，两段都是小写下划线）
_POINT_RE = re.compile(r'"([a-z][a-z_]*:[a-z][a-z_]*)"')

#: 把权限点作为参数传给这些函数即算「已消费」
#:
#: `_admin_cross_user_allowed` 是本项目 memory 端点的双门槛辅助函数
#: （角色 + 权限点），它接收的正是权限点名。
_CONSUMER_FUNCS = frozenset({
    "require_perm",
    "require_any_perm",
    "has_permission",
    "has_capability",
    "permissions_for_user",
    "require_kb_access",
    "_admin_cross_user_allowed",
})

#: 关键字参数名也承载权限点（`_kb_access(..., permission_point="kb:edit")`）
_PERMISSION_KWARGS = frozenset({"permission_point"})

_POINT_LITERAL_RE = re.compile(r"^[a-z][a-z_]*:[a-z][a-z_]*$")


def catalog_points() -> set[str]:
    text = CATALOG.read_text(encoding="utf-8")
    return set(_POINT_RE.findall(text))


def consumed_points() -> set[str]:
    """用 AST 扫描 app/ 下所有 py 文件，收集判定函数收到的权限点。

    为什么用 AST 而不是正则：判定调用常有嵌套括号与多行参数
    （`_kb_access(db, req, user, kb_id, "write", permission_point="kb:edit")`），
    正则要么漏、要么把注释里的字符串算进来。AST 精确到调用节点。
    """
    found: set[str] = set()
    for path in APP_DIR.rglob("*.py"):
        if path == CATALOG:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (SyntaxError, UnicodeDecodeError, OSError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func_name = _call_name(node.func)
            # 判定函数：位置参数与关键字参数里的字符串都算
            if func_name in _CONSUMER_FUNCS:
                for arg in [*node.args, *(kw.value for kw in node.keywords)]:
                    _collect_point(arg, found)
            # 任意函数的关键字参数 permission_point="x:y"
            for kw in node.keywords:
                if kw.arg in _PERMISSION_KWARGS:
                    _collect_point(kw.value, found)
    return found


def _call_name(func: ast.expr) -> str | None:
    """取调用名（支持 `deps.require_perm(...)` 这类属性访问）。"""
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _collect_point(node: ast.expr, found: set[str]) -> None:
    """字符串字面量且形如 `资源:动作` 时收进 found。"""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        if _POINT_LITERAL_RE.match(node.value):
            found.add(node.value)


def main() -> int:
    verbose = "-v" in sys.argv or "--verbose" in sys.argv
    declared = catalog_points()
    consumed = consumed_points()
    zero = sorted(declared - consumed)
    missing = sorted(set(zero) - set(ALLOWLIST))

    if verbose:
        print(f"declared={len(declared)} consumed={len(consumed)}")
        for point in sorted(declared):
            mark = "OK " if point in consumed else ("ALLOW" if point in ALLOWLIST else "ZERO")
            print(f"  [{mark}] {point}")

    if missing:
        print(
            f"[perm-consumers] FAIL: {len(missing)} 个权限点声明了但零消费 —— "
            "它们在矩阵里可勾选却不起作用（假开关）：",
            file=sys.stderr,
        )
        for point in missing:
            print(f"  - {point}", file=sys.stderr)
        print(
            "  修法：给对应端点加 require_perm(...)，或在 "
            "scripts/check_permission_consumers.py 的 ALLOWLIST 里写明原因。",
            file=sys.stderr,
        )
        return 1

    # 反向检查：ALLOWLIST 里的点若已被消费，说明例外过期了，应删掉
    stale = sorted(set(ALLOWLIST) - set(zero))
    if stale:
        print(
            f"[perm-consumers] FAIL: ALLOWLIST 中有 {len(stale)} 个点已被消费，"
            "例外条目应删除（清单只许变短）：",
            file=sys.stderr,
        )
        for point in stale:
            print(f"  - {point}", file=sys.stderr)
        return 1

    print(
        f"[perm-consumers] OK — {len(declared)} 个权限点全部有真实消费方"
        f"（例外 {len(ALLOWLIST)} 个）。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
