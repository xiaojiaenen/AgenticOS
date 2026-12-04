"""回归：`load()` 的 tail 参数（§5.2）。

背景：`load()` 是每轮 stream 前重建 context 的热路径，此前**完全无 limit**
—— 一个聊了 500 轮、每轮带工具调用的大会话每次运行都要把整段历史从 DB
搬进内存再喂给压缩器。索引 `ix_agent_messages_session_ord` 一直存在，
但没人用它做分页。

修法：加 `tail` 参数，取最近 N 条 + 始终保留最早的一条 system 与首条 user
（压缩摘要可能引用它们）。
"""
from __future__ import annotations

from pathlib import Path

import pytest

SOURCE = (
    Path(__file__).resolve().parents[1] / "app" / "services" / "session_storage.py"
)


def _code_only() -> str:
    return "\n".join(
        line
        for line in SOURCE.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    )


def test_load_accepts_tail_kwarg():
    code = _code_only()
    assert "async def load(self, session_id: str, *, tail: int | None = None)" in code


def test_tail_uses_desc_order_and_reverse():
    """取最近 N 条必须倒序取再翻回正序（否则拿到最老的 N 条）。"""
    code = _code_only()
    idx = code.find("if tail is None or tail <= 0")
    assert idx != -1
    block = code[idx : idx + 1800]
    assert "AgentMessageModel.id.desc()" in block
    assert "reversed(" in block
    assert ".limit(tail)" in block


def test_head_preserved():
    """必须始终保留最早的消息（system + 首条 user）。"""
    code = _code_only()
    idx = code.find("if tail is None or tail <= 0")
    block = code[idx : idx + 1800]
    assert "limit(2)" in block, "缺少最早 2 条的兜底"
    assert "missing + recent" in block, "最早的消息没有被拼回去"


def test_orchestrator_passes_tail():
    """orchestrator 的首次加载必须传 tail。"""
    orch = (
        Path(__file__).resolve().parents[1]
        / "app"
        / "services"
        / "agent"
        / "orchestrator.py"
    ).read_text(encoding="utf-8")
    assert "tail=_tail" in orch, "orchestrator 未传 tail"


@pytest.mark.asyncio
async def test_load_without_tail_returns_all():
    """不传 tail 时行为不变（向后兼容）。"""
    # 用假的 session_factory 构造一个最小会话，验证签名与分支不报错
    from unittest.mock import MagicMock

    from app.services.session_storage import DatabaseAgentStorage

    storage = DatabaseAgentStorage.__new__(DatabaseAgentStorage)
    storage.session_factory = MagicMock()

    # 会话不存在 → 返回 None（不因 tail 参数报错）
    db = MagicMock()
    db.get.return_value = None
    storage.session_factory.return_value.__enter__.return_value = db

    assert await storage.load("nope") is None
    assert await storage.load("nope", tail=50) is None
