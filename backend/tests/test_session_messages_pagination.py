"""回归：会话历史游标分页（§5.2 / 用户决策「动态加载分页」）。

背景：``GET /sessions/{id}/messages`` 一次返回**全部**消息。长会话（几百轮、
每轮带工具调用）刷新时要把整段历史搬进内存、序列化、再传给前端。

为什么不用 offset 分页：消息会持续追加，offset 在新增后整体错位 ——
用户翻到第 2 页时若来了新消息，第 2 页会重复或漏掉条目。id 单调递增且
稳定，适合做游标。

本测试用真实 SQLite 验证 ``load_message_page`` 的游标语义：
- 不传游标 = 最新一页
- 传游标 = 更早一页，且两页不重叠
- ``has_more`` 正确
- 返回顺序始终升序（与展示一致）
"""
from __future__ import annotations

import json
from uuid import uuid4

import pytest

from app.db.models import AgentMessageModel, AgentSessionModel
from app.db.session import create_db_session
from app.services.session_storage import DatabaseAgentStorage


def _dump(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _seed(session_id: str, count: int) -> None:
    with create_db_session() as db:
        db.add(
            AgentSessionModel(
                session_id=session_id,
                system_prompt="你是测试助手",
                metadata_json="{}",
            )
        )
        for i in range(count):
            db.add(
                AgentMessageModel(
                    session_id=session_id,
                    role="user" if i % 2 == 0 else "assistant",
                    content_text=f"消息 {i}",
                    message_json=_dump({"role": "user" if i % 2 == 0 else "assistant", "content": f"消息 {i}"}),
                )
            )
        db.commit()


@pytest.mark.asyncio
async def test_first_page_returns_latest_and_sorted_asc():
    sid = f"page-{uuid4().hex[:8]}"
    _seed(sid, 10)

    storage = DatabaseAgentStorage()
    messages, has_more = await storage.load_message_page(sid, before_id=None, limit=4)

    assert has_more is True
    assert len(messages) == 4
    # 最新一页 = 最后 4 条（消息 6,7,8,9），且按升序返回
    contents = [m.content for m in messages]
    assert contents == ["消息 6", "消息 7", "消息 8", "消息 9"]


@pytest.mark.asyncio
async def test_cursor_walks_back_without_overlap():
    sid = f"page-{uuid4().hex[:8]}"
    _seed(sid, 10)

    storage = DatabaseAgentStorage()

    page1, more1 = await storage.load_message_page(sid, before_id=None, limit=4)
    assert more1 is True
    cursor = page1[0].metadata["_row_id"]

    page2, more2 = await storage.load_message_page(sid, before_id=cursor, limit=4)
    assert more2 is True
    page3, more3 = await storage.load_message_page(sid, before_id=page2[0].metadata["_row_id"], limit=4)

    # 三页按「从旧到新」拼接（page3 → page2 → page1）必须是完整 10 条、
    # 无重复、升序。注意 page1 是**最新**一页，所以拼在前面的应是最早的 page3。
    all_contents = [m.content for m in page3] + [m.content for m in page2] + [m.content for m in page1]
    assert len(all_contents) == 10
    assert len(set(all_contents)) == 10
    assert all_contents == [f"消息 {i}" for i in range(10)]
    # 最后一页取完后不应再有更多
    assert more3 is False


@pytest.mark.asyncio
async def test_exact_page_boundary_reports_no_more():
    """恰好整页时 has_more 必须为 False（多取一条的判断不能差一）。"""
    sid = f"page-{uuid4().hex[:8]}"
    _seed(sid, 4)

    storage = DatabaseAgentStorage()
    messages, has_more = await storage.load_message_page(sid, before_id=None, limit=4)

    assert len(messages) == 4
    assert has_more is False


@pytest.mark.asyncio
async def test_unknown_session_returns_empty():
    storage = DatabaseAgentStorage()
    messages, has_more = await storage.load_message_page(f"missing-{uuid4().hex[:8]}", limit=10)
    assert messages == []
    assert has_more is False


@pytest.mark.asyncio
async def test_row_id_cursor_is_monotonic():
    """游标必须严格递减，否则前端翻页会原地打转。"""
    sid = f"page-{uuid4().hex[:8]}"
    _seed(sid, 6)

    storage = DatabaseAgentStorage()
    page1, _ = await storage.load_message_page(sid, limit=3)
    c1 = page1[0].metadata["_row_id"]
    page2, _ = await storage.load_message_page(sid, before_id=c1, limit=3)
    c2 = page2[0].metadata["_row_id"]

    assert c2 < c1
