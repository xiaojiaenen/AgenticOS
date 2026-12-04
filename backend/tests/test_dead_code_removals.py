"""回归：§5.1 两处死代码删除（2026-12-04）。

## 1. `require_admin` 已删除

此前我误判为「12 处引用仍在用」—— 那是只统计字符串出现次数，没区分
注释与代码。逐行核对后真相：

- 全仓 `require_admin` 出现 9 处
- **8 处是注释/文档字符串**
- 唯一的代码定义就是函数本身
- `Depends(require_admin)` **一处都没有**

所有端点早已改走 `require_perm(权限点)`。

## 2. `native/async_sub_agent.py` 已删除

`AsyncSubAgentManager` / `AsyncSubAgent` / `AsyncTaskHandle`（约 250 行）
在 wuwei 退役后**零引用**。同模块的 `MAX_STEPS_LIMIT_MESSAGE` 仍被
`engine.py` 使用，已搬到 `native/engine_messages.py`。
"""
from __future__ import annotations

import re
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"


def _code_lines(path: Path) -> list[tuple[int, str]]:
    """返回 (行号, 代码行)，排除注释与 docstring 起止行。"""
    out = []
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#") or s.startswith('"""') or s.startswith("*"):
            continue
        out.append((i, line))
    return out


class TestRequireAdminRemoved:
    def test_no_definition(self):
        """`def require_admin` 必须已删除。"""
        for py in APP.rglob("*.py"):
            for i, line in _code_lines(py):
                assert "def require_admin" not in line, (
                    f"{py.relative_to(APP)}:{i} 仍有定义"
                )

    def test_no_dependency_usage(self):
        """`Depends(require_admin)` 不能出现。"""
        for py in APP.rglob("*.py"):
            # 只看代码行：删除说明注释里会提到这个名字
            for i, line in _code_lines(py):
                assert "Depends(require_admin)" not in line, (
                    f"{py.relative_to(APP)}:{i} 仍在使用"
                )

    def test_import_still_fails(self):
        """模块级导入必须失败（证明真的删了）。"""
        import pytest

        with pytest.raises(ImportError):
            from app.api.deps import require_admin  # noqa: F401

    def test_endpoints_use_require_perm(self):
        """端点仍走 require_perm（删除不能破坏鉴权）。"""
        found = False
        for py in (APP / "api" / "v1" / "endpoints").rglob("*.py"):
            if "require_perm" in py.read_text(encoding="utf-8"):
                found = True
                break
        assert found, "端点不再使用 require_perm —— 鉴权链路断了"

    def test_deletion_is_documented(self):
        """deps.py 里要留删除说明（避免有人"好心"加回来）。"""
        src = (APP / "api" / "deps.py").read_text(encoding="utf-8")
        assert "require_admin` 已删除" in src or "require_admin 已删除" in src


class TestAsyncSubAgentRemoved:
    def test_module_deleted(self):
        p = APP / "services" / "agent" / "native" / "async_sub_agent.py"
        assert not p.exists(), "async_sub_agent.py 仍存在"

    def test_no_imports_of_it(self):
        for py in APP.rglob("*.py"):
            text = py.read_text(encoding="utf-8")
            assert "native.async_sub_agent" not in text, (
                f"{py.relative_to(APP)} 仍导入已删除模块"
            )

    def test_manager_class_gone(self):
        """`AsyncSubAgentManager` 不能再被定义或引用。

        只查**结构性代码行**（`class` / `import` / `from` / 赋值）——
        `engine_messages.py` 的多行 docstring 里会提到这个类名作为历史说明，
        那不是引用。
        """
        for py in APP.rglob("*.py"):
            for i, line in _code_lines(py):
                s = line.strip()
                structural = (
                    s.startswith("class ")
                    or s.startswith("import ")
                    or s.startswith("from ")
                    or "AsyncSubAgentManager(" in s
                )
                if structural:
                    assert "AsyncSubAgentManager" not in s, (
                        f"{py.relative_to(APP)}:{i} 仍有定义/引用：{s[:60]}"
                    )


class TestEngineMessagesExtracted:
    def test_module_exists(self):
        p = APP / "services" / "agent" / "native" / "engine_messages.py"
        assert p.exists()

    def test_constant_importable(self):
        from app.services.agent.native.engine_messages import (
            MAX_STEPS_LIMIT_MESSAGE,
        )

        assert "{max_steps}" in MAX_STEPS_LIMIT_MESSAGE
        assert "max_steps" in MAX_STEPS_LIMIT_MESSAGE

    def test_single_definition_in_repo(self):
        """全仓只能有一处赋值定义。"""
        defs = []
        for py in APP.rglob("*.py"):
            for i, line in _code_lines(py):
                if re.match(r"^MAX_STEPS_LIMIT_MESSAGE\s*=", line.strip()):
                    defs.append(f"{py.relative_to(APP)}:{i}")
        assert len(defs) == 1, f"多处定义：{defs}"

    def test_consumers_use_new_module(self):
        """engine 与 factory 都从新模块导入。"""
        engine = (
            APP / "services" / "agent" / "langgraph_engine" / "engine.py"
        ).read_text(encoding="utf-8")
        factory = (APP / "services" / "agent" / "factory.py").read_text(
            encoding="utf-8"
        )
        assert "native.engine_messages import" in engine
        assert "native.engine_messages import" in factory

    def test_formats_without_error(self):
        from app.services.agent.native.engine_messages import (
            MAX_STEPS_LIMIT_MESSAGE,
        )

        out = MAX_STEPS_LIMIT_MESSAGE.format(max_steps=30)
        assert "30" in out
        assert "{" not in out
