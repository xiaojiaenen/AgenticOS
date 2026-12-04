"""针对本轮安全与并发修复的回归测试集。"""

from __future__ import annotations

import asyncio
import io
import stat
import zipfile
from types import SimpleNamespace

import pytest

from app.core.data_path import (
    current_workspace_dir,
    enforce_session_workspace,
    set_current_session_id,
    set_current_user_id,
)
from app.services.agent.langgraph_engine.chat_model import (
    _usage_tracker_var,
    reset_usage_tracker,
    set_usage_tracker,
)
from app.services.interactions import InteractionBroker
from app.services.skill_service import SkillService
from app.services.website_deploy_service import WebsiteDeployService
from app.tools.dataframe_tools import CodeRejected, _validate_code
from app.services.agent.native.tool_registry import ToolRegistry
from app.tools.website_file_tools import _SCOPED_FILE_TOOL_NAMES, register_website_file_tools


def test_dataframe_blocks_alias_from_import_and_instance_io():
    with pytest.raises(CodeRejected):
        _validate_code("import pandas as p\np.read_pickle('/tmp/a.pkl')")
    with pytest.raises(CodeRejected):
        _validate_code("from pandas import read_csv\nread_csv('/etc/passwd')")
    with pytest.raises(CodeRejected):
        _validate_code("result = df.to_csv('/tmp/leak.csv')")
    tree = _validate_code("result = df.groupby('dept')['score'].mean()")
    assert tree is not None


def test_enforce_session_workspace_blocks_posix_unc_and_traversal():
    set_current_user_id(999)
    set_current_session_id("s_test_ws")
    try:
        ws_dir = current_workspace_dir(create=True).resolve()
        with pytest.raises(ValueError, match="workspace"):
            enforce_session_workspace("/etc/passwd")
        with pytest.raises(ValueError, match="workspace"):
            enforce_session_workspace(r"\\attacker\share\file")
        with pytest.raises(ValueError, match="workspace"):
            enforce_session_workspace("../u888_other")
        resolved = enforce_session_workspace(str(ws_dir))
        assert resolved == ws_dir
    finally:
        set_current_user_id(0)
        set_current_session_id("")


def test_website_file_tools_do_not_expose_workspace_param():
    registry = ToolRegistry()
    register_website_file_tools(registry)
    for name in _SCOPED_FILE_TOOL_NAMES:
        tool = registry.get(name)
        assert tool is not None, f"missing registered tool {name}"
        props = tool.parameters.properties if tool.parameters is not None else {}
        assert "workspace" not in props, f"{name} 不应暴露 workspace 入参"


def test_website_deploy_rejects_foreign_project_slug():
    service = WebsiteDeployService()
    with pytest.raises(PermissionError):
        service.request_deploy(
            session_id="sess_a",
            project_slug="u999_sforeign_v1",
            stack="react",
            requested_by=100,
        )


@pytest.mark.anyio
async def test_usage_tracker_contextvar_isolated_across_concurrent_tasks():
    t1 = SimpleNamespace(name="tracker_1")
    t2 = SimpleNamespace(name="tracker_2")

    async def worker(tracker, expected_name: str):
        token = set_usage_tracker(tracker)
        try:
            await asyncio.sleep(0.01)
            assert _usage_tracker_var.get() is tracker
            assert _usage_tracker_var.get().name == expected_name
        finally:
            reset_usage_tracker(token)

    await asyncio.gather(worker(t1, "tracker_1"), worker(t2, "tracker_2"))
    assert _usage_tracker_var.get() is None


@pytest.mark.anyio
async def test_interaction_broker_resolve_by_session_across_worker_state(monkeypatch):
    import app.services.interactions as interactions_mod

    monkeypatch.setattr(interactions_mod, "is_redis_memory", lambda: False)
    broker_worker_a = InteractionBroker(default_timeout_seconds=2.0)
    broker_worker_b = InteractionBroker(default_timeout_seconds=2.0)

    async def requester():
        return await broker_worker_a.request("sess-cross-1", "decision", {"question": "go?"})

    task = asyncio.create_task(requester())
    await asyncio.sleep(0.05)

    assert broker_worker_b.pending_count("sess-cross-1") == 0
    resolved = await broker_worker_b.resolve_by_session(
        "sess-cross-1", "decision", {"approved": True, "choice": "yes"}
    )
    assert resolved is True
    outcome = await task
    assert outcome["choice"] == "yes"


def test_skill_zip_rejects_symlink_and_oversized_uncompressed_bom():
    buf_symlink = io.BytesIO()
    with zipfile.ZipFile(buf_symlink, "w") as zf:
        info = zipfile.ZipInfo("SKILL.md")
        info.create_system = 3  # Unix
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, "/etc/passwd")
    buf_symlink.seek(0)
    with zipfile.ZipFile(buf_symlink, "r") as zf:
        with pytest.raises(ValueError, match="Symlink"):
            SkillService._validate_zip_members(zf)

    buf_bomb = io.BytesIO()
    with zipfile.ZipFile(buf_bomb, "w") as zf:
        zf.writestr("SKILL.md", "---\nname: test\ndescription: d\n---\nhi")
    buf_bomb.seek(0)
    with zipfile.ZipFile(buf_bomb, "r") as zf:
        # 模拟超过 100 MB 解压体积的恶意条目
        zf.infolist()[0].file_size = 200 * 1024 * 1024
        with pytest.raises(ValueError, match="maximum uncompressed size"):
            SkillService._validate_zip_members(zf)
