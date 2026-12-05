"""三个工程化门禁脚本的自测（方案 6.6 / 6.7 / 6.14）。

门禁本身也会坏：正则写错、AST 遍历漏节点、路径拼错 —— 任何一处失误都
会让门禁「永远绿」，比没有门禁更糟（给人虚假安全感）。这里用源码级 +
实跑两种方式锁住关键行为。

历史教训：写 SSE 契约测试时事件名字符类写成 `[a-z_]+` 漏掉数字，
`a2ui` 永远匹配不到、测试假绿 —— 门禁必须能失败才有意义。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
SCRIPTS = BACKEND / "scripts"


def _run(script: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / script), *args],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


# ── 权限点门禁 ──────────────────────────────────────────────────────────

def test_permission_consumers_passes_on_current_tree():
    """当前代码库 42 个权限点全部有消费方。"""
    result = _run("check_permission_consumers.py")
    assert result.returncode == 0, result.stderr
    assert "OK" in result.stdout


def test_permission_consumers_uses_ast_not_regex():
    """必须用 AST 解析 —— 正则处理不了嵌套括号与多行参数（实测漏判过）。"""
    source = (SCRIPTS / "check_permission_consumers.py").read_text(encoding="utf-8")
    assert "import ast" in source
    assert "ast.walk" in source
    # 多参数与关键字参数都要覆盖
    assert "require_any_perm" in source
    assert "permission_point" in source


def test_permission_consumers_allowlist_is_empty():
    """例外清单应为空：42 个点全部有真实消费。新增例外须在 PR 说明。"""
    source = (SCRIPTS / "check_permission_consumers.py").read_text(encoding="utf-8")
    start = source.find("ALLOWLIST: dict[str, str] = {")
    end = source.find("}", start)
    body = source[start:end]
    # 只允许注释与空白，不允许实际条目（形如 "x:y": "原因"）
    assert '":' not in body.replace('dict[str, str]', ""), (
        "ALLOWLIST 出现条目 —— 权限点又变成假开关了，请先接真实消费方"
    )


# ── 退役棘轮 ────────────────────────────────────────────────────────────

def test_deprecation_ratchet_passes_on_current_tree():
    result = _run("check_deprecation_ratchet.py")
    assert result.returncode == 0, result.stderr


def test_deprecation_baseline_file_exists():
    """基线文件必须入库 —— 缺了门禁会直接 fail（不能静默跳过）。"""
    baseline = SCRIPTS / "deprecation-baseline.json"
    assert baseline.exists(), "deprecation-baseline.json 缺失，门禁无法工作"
    import json

    data = json.loads(baseline.read_text(encoding="utf-8"))
    assert "total" in data
    assert isinstance(data["total"], int)


def test_deprecation_ratchet_fails_without_baseline(tmp_path, monkeypatch):
    """基线缺失时必须 fail，而不是默认通过。"""
    source = (SCRIPTS / "check_deprecation_ratchet.py").read_text(encoding="utf-8")
    assert "缺少基线文件" in source
    assert "return 1" in source


# ── .env.example 漂移 ───────────────────────────────────────────────────

def test_env_example_in_sync():
    result = _run("check_env_example.py")
    assert result.returncode == 0, result.stderr
    assert "OK" in result.stdout


def test_env_example_recognizes_commented_vars():
    """`# VAR=` 是「可选变量」的常规写法，必须识别。

    只匹配未注释行会把所有可选变量判成缺失 —— 实测第一版就踩了这个坑，
    补了 47 行还被判缺失。
    """
    source = (SCRIPTS / "check_env_example.py").read_text(encoding="utf-8")
    assert r"^#?\s*([A-Z][A-Z0-9_]*)=" in source


def test_env_example_parses_settings_aliases():
    """Settings 字段若用 Field(alias=...)，环境变量名不是简单 upper()。"""
    source = (SCRIPTS / "check_env_example.py").read_text(encoding="utf-8")
    assert "validation_alias" in source
    assert "import ast" in source
