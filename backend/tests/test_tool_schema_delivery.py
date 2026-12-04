"""回归：内置工具的参数 schema 必须真实下发（而不是空对象）。

背景（P0 缺陷，2026-12-04 修复）：
``gateway.tools_to_openai`` 里写的是
``getattr(tool, "schema", None) or getattr(tool, "args_schema", None)``。
pydantic v2 下 ``getattr(tool, "schema")`` 返回的是**绑定的废弃方法**
``BaseModel.schema``（真值），于是走 ``callable(schema) → schema()`` 分支，
抛 ``PydanticInvalidForJsonSchema``，被 ``except`` 吞掉后降级成
``{"type": "object", "properties": {}}``。

后果：``ls`` / ``read_file`` / ``glob`` / ``grep`` / ``task`` 的
``parameters`` 全是空对象，模型看不到任何参数名，只能靠描述里的中文提示猜。

团队为此写了三层补偿（``ToolArgRepairMiddleware`` 的别名修复与默认值、
``factory`` 里的三段中文长描述、默认参数注入）—— 本质是在补这一个 bug。
schema 修好后三层补偿一并删除；本文件锁住"schema 非空"这个契约，
防止补丁以任何形式回潮。

（本文件原名 test_tool_arg_repair.py，测的是已删除的别名修复 middleware。）
"""

from __future__ import annotations

from langchain_core.tools import BaseTool
from langchain_core.tools import tool as lc_tool

from app.services.agent.native.gateway import tools_to_openai


def _props(item: dict) -> dict:
    return (item.get("function") or {}).get("parameters", {}).get("properties", {}) or {}


@lc_tool
def sample_read_file(file_path: str, offset: int = 0, limit: int = 2000) -> str:
    """Read a file."""
    return ""


@lc_tool
def sample_glob(pattern: str, path: str = "/") -> str:
    """Find files by glob."""
    return ""


@lc_tool
def sample_grep(pattern: str, path: str = "/", glob: str | None = None) -> str:
    """Search contents."""
    return ""


def test_langchain_tools_keep_parameters():
    """LangChain 工具经转换器后必须保留完整参数名。"""
    out = tools_to_openai([sample_read_file, sample_glob, sample_grep])
    assert out is not None
    by_name = {item["function"]["name"]: item for item in out}

    assert set(_props(by_name["sample_read_file"])) == {"file_path", "offset", "limit"}
    assert set(_props(by_name["sample_glob"])) == {"pattern", "path"}
    assert set(_props(by_name["sample_grep"])) == {"pattern", "path", "glob"}


def test_builtin_filesystem_tools_have_parameters():
    """DeepAgents 内置文件系统工具的参数必须非空（修复前全是 {}）。"""
    from deepagents.backends import FilesystemBackend
    from deepagents.middleware.filesystem import FilesystemMiddleware

    backend = FilesystemBackend(root_dir="data", virtual_mode=True)
    mw = FilesystemMiddleware(backend=backend)
    out = tools_to_openai(mw.tools)
    assert out is not None

    by_name = {item["function"]["name"]: item for item in out}
    for name in ("ls", "read_file", "glob", "grep"):
        assert name in by_name, f"缺少内置工具 {name}"
        props = _props(by_name[name])
        assert props, f"{name} 的 parameters.properties 为空（schema 下发回归）"

    # 具体键名：read_file 用 file_path（不是 path）——这正是当初要打补丁的原因
    assert "file_path" in _props(by_name["read_file"])
    assert "path" in _props(by_name["ls"])
    assert "pattern" in _props(by_name["glob"])


def test_tools_to_openai_never_returns_empty_params_for_lc_tools():
    """穷举检查：任何 LangChain BaseTool 都不应被降级成空参数。"""
    from deepagents.backends import FilesystemBackend
    from deepagents.middleware.filesystem import FilesystemMiddleware

    backend = FilesystemBackend(root_dir="data", virtual_mode=True)
    mw = FilesystemMiddleware(backend=backend)

    out = tools_to_openai(mw.tools) or []
    empty = [
        item["function"]["name"]
        for item in out
        if isinstance(item, dict) and item.get("type") == "function" and not _props(item)
    ]
    assert empty == [], f"以下工具参数被降级成空对象：{empty}"


def test_arg_repair_middleware_removed():
    """补偿层必须已删除：留着会掩盖模型真实的 schema 误解。

    默认值（ls 补 path="/"）会让 ls 永远列根目录，别名改写（path→file_path）
    会让模型以为 path 是合法参数名。
    """
    import app.services.agent.langgraph_engine.tools_adapter as adapter

    assert not hasattr(adapter, "ToolArgRepairMiddleware"), (
        "ToolArgRepairMiddleware 是 schema bug 的补丁，schema 修好后不应再存在"
    )


def test_factory_no_longer_injects_arg_repair():
    """factory 组装中间件时不得再挂参数修复。"""
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "app/services/agent/factory.py"
    text = src.read_text(encoding="utf-8")
    assert "ToolArgRepairMiddleware" not in text.replace(
        "# 曾在此处挂 ToolArgRepairMiddleware", ""
    ), "factory 仍在引用已删除的补偿中间件"


def test_non_lc_tool_still_works():
    """自研 Tool dataclass 走 args_schema 分支，行为不变。"""

    class FakeSchema:
        @staticmethod
        def model_json_schema() -> dict:
            return {"type": "object", "properties": {"q": {"type": "string"}}}

    class FakeTool:
        name = "fake"
        description = "fake tool"
        args_schema = FakeSchema()

    assert not isinstance(FakeTool(), BaseTool)

    out = tools_to_openai([FakeTool()])
    assert out is not None
    assert "q" in _props(out[0])
