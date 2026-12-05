#!/usr/bin/env python
""".env.example 漂移检查（方案 6.14 的务实版）。

## 为什么需要

`app/core/config.py` 的 Settings 每加一个字段，`.env.example` 就该同步
补一行说明。但这是纯人工纪律 —— 实测漏过很多次（新增的
`AGENTICOS_PG_TEST_URL`、`LLM_COOKIE_LOGIN_GRACE_SECONDS` 等都没进示例）。

本脚本**只做检查、不自动改写**：自动生成会把中文注释、分组顺序、
示例值全部冲掉，反而降低可读性。检查的是「config.py 有、example 没有」
这个单向漂移 —— 反向（example 有但 config 已删）也算问题。

用法：
    python scripts/check_env_example.py          # CI 校验
    python scripts/check_env_example.py -v       # 打印缺失清单
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
CONFIG = BACKEND / "app" / "core" / "config.py"
EXAMPLE = BACKEND / ".env.example"

#: 这些字段是内部派生/别名，不需要在 .env.example 出现
INTERNAL_FIELDS = frozenset({
    "model_config",
    "model_fields",
})

#: 在 Settings 之外读取的环境变量（原始 os.environ，早于 pydantic Settings）。
#: 它们合理地存在于 .env.example 但不该出现在 config.py 的 Settings 里。
EXTERNAL_ENV_VARS = frozenset({
    "SOPS_FILE",      # secret_loader 在 Settings 读 env 之前解密合并
    "SOPS_BINARY",    # 同上：覆盖 sops 可执行文件路径
})

#: Settings 里这些字段名到环境变量名的映射不是简单 upper()，
#: 但 Field(alias=...) / validation_alias 会显式声明，脚本会读 alias。
_ALIAS_KWARGS = ("alias", "validation_alias")


def settings_env_names() -> set[str]:
    """解析 config.py，提取 Settings 类所有字段对应的环境变量名。"""
    tree = ast.parse(CONFIG.read_text(encoding="utf-8"), filename=str(CONFIG))
    names: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        # 找 Settings 类（可能叫 Settings / AppSettings）
        if not node.name.lower().endswith("settings"):
            continue
        for stmt in node.body:
            if not isinstance(stmt, ast.AnnAssign) or not isinstance(stmt.target, ast.Name):
                continue
            field = stmt.target.id
            if field in INTERNAL_FIELDS or field.startswith("_"):
                continue
            env_name = field.upper()
            # 读 Field(alias="X") / Field(validation_alias="X")
            value = stmt.value
            if isinstance(value, ast.Call):
                for kw in value.keywords:
                    if kw.arg in _ALIAS_KWARGS and isinstance(kw.value, ast.Constant):
                        if isinstance(kw.value.value, str):
                            env_name = kw.value.value
            names.add(env_name)
    return names


def example_names() -> set[str]:
    """读取 .env.example 里声明的变量名。

    同时识别 `VAR=...` 与 `# VAR=...`（注释形式是「可选变量」的常规写法，
    .env.example 里大量使用 —— 只匹配未注释的会把它们全判成缺失）。
    """
    text = EXAMPLE.read_text(encoding="utf-8")
    return set(re.findall(r"^#?\s*([A-Z][A-Z0-9_]*)=", text, re.MULTILINE))


def main() -> int:
    verbose = "-v" in sys.argv or "--verbose" in sys.argv
    settings = settings_env_names()
    example = example_names()

    missing_in_example = sorted(settings - example)
    stale_in_example = sorted(example - settings - EXTERNAL_ENV_VARS)

    if verbose:
        print(f"settings fields={len(settings)} example vars={len(example)}")

    failed = False
    if missing_in_example:
        failed = True
        print(
            f"[env-example] FAIL: {len(missing_in_example)} 个 Settings 字段"
            " 在 .env.example 里没有声明：",
            file=sys.stderr,
        )
        for name in missing_in_example:
            print(f"  - {name}", file=sys.stderr)

    if stale_in_example:
        failed = True
        print(
            f"[env-example] FAIL: .env.example 里有 {len(stale_in_example)} 个"
            " 变量在 config.py 中已不存在（过期示例会误导部署）：",
            file=sys.stderr,
        )
        for name in stale_in_example:
            print(f"  - {name}", file=sys.stderr)

    if failed:
        print(
            "  修法：在 backend/.env.example 同步增删对应行（含注释说明）。",
            file=sys.stderr,
        )
        return 1

    print(f"[env-example] OK — {len(settings)} 个环境变量与 config.py 一致。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
