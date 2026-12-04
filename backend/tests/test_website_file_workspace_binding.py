"""回归：website 模式的文件工具必须绑定到网站项目目录。

线上实测故障：模板里明明有 ``js/main.js``，模型连续 3 次
``read_text_file("js/main.js")`` 都报「文件不存在」，随后只能请求审批列目录
（用户看到「老的自研工具 + 审批刷屏」）。

根因：website 项目目录存在 ContextVar 里，而 LangGraph 每个工具调用跑在
独立 task —— ``copy_template`` 里 ``set()`` 的值不会回写父上下文；后端重启
后进程内缓存（``_website_dir_cache``）也会清空。文件工具于是落到会话工作区，
相对路径全部解析错。

修复：模式（response_mode）在 orchestrator 父上下文里先种好；文件工具在
website 模式下发现绑定丢失时，按 user/session 前缀探测最新项目目录兜底。
"""

import asyncio

import pytest

from app.core import data_path
from app.tools import website_file_tools, website_tools


@pytest.fixture()
def env(tmp_path, monkeypatch):
    websites = tmp_path / "websites"
    workspaces = tmp_path / "workspaces"
    websites.mkdir()
    workspaces.mkdir()
    monkeypatch.setattr(website_tools, "WEBSITES_DIR", websites)
    monkeypatch.setattr(data_path, "WORKSPACES_DIR", workspaces)
    # 虚拟路径解析按 DATA_DIR 把 /websites/... 映射回磁盘
    monkeypatch.setattr(data_path, "DATA_DIR", tmp_path)

    project = websites / "u7_sSESS1_v1"
    (project / "js").mkdir(parents=True)
    (project / "index.html").write_text("<html></html>", encoding="utf-8")
    (project / "js" / "main.js").write_text("console.log(1)", encoding="utf-8")

    tokens = [
        data_path._current_user_id.set(7),
        data_path._current_session_id.set("SESS1"),
        data_path._current_website_dir.set(""),
        data_path._current_response_mode.set("website"),
    ]
    data_path._website_dir_cache.clear()
    yield project
    for var, token in zip(
        (
            data_path._current_user_id,
            data_path._current_session_id,
            data_path._current_website_dir,
            data_path._current_response_mode,
        ),
        tokens,
    ):
        var.reset(token)
    data_path._website_dir_cache.clear()


def test_website_mode_falls_back_to_project_dir_when_binding_lost(env):
    project = env
    # 模拟 copy_template 的 set() 丢失 / 重启后缓存清空
    assert data_path.get_current_website_dir() == ""
    assert website_file_tools._effective_workspace() == str(project)
    # 探测成功后会顺便补上绑定（后续工具调用不再重复探测）
    assert data_path.get_current_website_dir() == str(project)


def test_general_mode_still_uses_session_workspace(env):
    data_path.set_current_response_mode("general")
    ws = website_file_tools._effective_workspace()
    assert ws.replace("\\", "/").endswith("workspaces/u7/sSESS1")
    assert ws != str(env)


def test_read_text_file_reads_template_file_after_fallback(env):
    """用户报障路径：绑定丢失时 read_text_file("js/main.js") 必须成功。"""
    from app.services.agent.native.tool_registry import ToolRegistry

    registry = ToolRegistry()
    website_file_tools.register_website_file_tools(registry)
    tool = registry.get("read_text_file")
    assert tool is not None
    result = asyncio.run(tool.invoke({"path": "js/main.js"}))
    assert result["ok"] is True
    assert result["content"] == "console.log(1)"


def test_file_approval_scope_excludes_reads():
    """读/列目录默认不进审批：逐次确认只该拦写类操作。

    线上实测：用户读文件、列目录都要点批准，审批弹窗刷屏；读取是非破坏性
    操作，默认放行，管理员仍可在子工具开关里显式加回。
    """
    from app.services.tool_config_service import TOOL_CATALOG

    scope = TOOL_CATALOG["file"]["approval_scope"]
    assert "read_text_file" not in scope
    assert "list_files" not in scope
    for write_tool in (
        "write_text_file",
        "append_text_file",
        "replace_text_in_file",
        "delete_file",
    ):
        assert write_tool in scope


# ── 虚拟路径兼容：内置 ls/glob 给出的 /websites/... 直接可用 ──────────


def _read_tool():
    from app.services.agent.native.tool_registry import ToolRegistry

    registry = ToolRegistry()
    website_file_tools.register_website_file_tools(registry)
    return registry.get("read_text_file")


def test_scoped_read_accepts_virtual_absolute_path(env):
    """模型从内置 glob 拿到 /websites/<slug>/... 后直接读，不该再报越界。"""
    project = env
    tool = _read_tool()
    result = asyncio.run(
        tool.invoke({"path": f"/websites/{project.name}/js/main.js"})
    )
    assert result["ok"] is True
    assert result["content"] == "console.log(1)"


def test_scoped_read_accepts_virtual_path_into_session_workspace(env):
    """会话工作区的 outputs/ 也能用虚拟路径读（网站模式两个根都可用）。"""
    from app.core import data_path as dp

    outputs = dp.current_workspace_dir(create=True) / "outputs"
    outputs.mkdir(parents=True, exist_ok=True)
    (outputs / "report.csv").write_text("a,b,1,2", encoding="utf-8")

    tool = _read_tool()
    result = asyncio.run(
        tool.invoke({"path": "/workspaces/u7/sSESS1/outputs/report.csv"})
    )
    assert result["ok"] is True
    assert "a,b" in result["content"]


def test_scoped_read_rejects_virtual_path_outside_scope(env):
    """别的用户/项目的虚拟路径必须拒绝 —— 兼容写法不能扩大读取范围。"""
    other = env.parent / "u9_sOTHER_v1"
    other.mkdir()
    (other / "secret.txt").write_text("top secret", encoding="utf-8")

    tool = _read_tool()
    with pytest.raises(ValueError, match="不在当前项目/会话工作区内"):
        asyncio.run(
            tool.invoke({"path": f"/websites/{other.name}/secret.txt"})
        )


def test_general_mode_ignores_stale_website_binding(env):
    """同一会话切到通用模式后，旧网站目录不能继续劫持文件工具根。

    线上故障：会话缓存里还留着网站项目目录，通用模式的 read_text_file
    仍以项目为根，模型看到「工作区在 website / outputs 之间漂移」。
    """
    data_path.set_current_response_mode("general")
    data_path.set_current_website_dir(str(env))

    workspace = website_file_tools._effective_workspace()
    assert workspace != str(env)
    assert workspace.replace("\\", "/").endswith("workspaces/u7/sSESS1")
