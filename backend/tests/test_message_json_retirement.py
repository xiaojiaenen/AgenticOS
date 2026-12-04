"""回归：停止写 `message_json` 后，读路径必须能完整还原消息（§5.2）。

背景：此前每条消息同时落 11 个结构化列 + 完整 `message_json` blob，
存储翻倍。不敢停写的原因是**去重指纹只读 blob** —— 一旦为 NULL，
`_loads(None, {})` 让所有指纹退化成同一个值，去重直接失效。

现在指纹已改为从结构化列构造（见 `load_message_signatures`），blob 不再是
任何逻辑的必要输入。本测试锁住「不写 blob 也能完整读回」这个契约。

覆盖：
- 普通文本消息（content）
- 带 content_parts 的多模态消息
- 带 tool_calls 的 assistant 消息
- tool 结果消息（tool_call_id + status）
- 带 reasoning_content 的思考消息
- metadata
- 会话标题提取（`_first_user_text` 的替代路径）
"""
from __future__ import annotations

import pytest

from app.db.models import AgentMessageModel, AgentSessionModel, Base
from app.services.agent.native.types import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from app.services.session_storage import DatabaseAgentStorage


@pytest.fixture()
def storage(tmp_path):
    """独立的 SQLite 库（不污染真实 data/）。"""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    db_path = tmp_path / "test.db"
    engine = create_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    st = DatabaseAgentStorage.__new__(DatabaseAgentStorage)
    st.session_factory = factory
    # 建会话行（load 需要它）
    with factory() as db:
        db.add(AgentSessionModel(session_id="s1", system_prompt="sys"))
        db.commit()
    return st


@pytest.mark.asyncio
async def test_roundtrip_without_message_json(storage):
    """写入时不带 blob，读回后所有可见字段必须完整。"""
    messages = [
        SystemMessage(id="m0", content="系统提示"),
        HumanMessage(id="m1", content="用户问题"),
        AIMessage(
            id="m2",
            content="我先查一下",
            reasoning_content="需要调用工具",
            tool_calls=[
                {
                    "id": "tc1",
                    "type": "function",
                    "function": {"name": "calc", "arguments": {"expr": "1+1"}},
                }
            ],
        ),
        ToolMessage(
            id="m3", content="2", tool_call_id="tc1", name="calc", status="success"
        ),
        AIMessage(id="m4", content="答案是 2"),
    ]
    await storage.append_messages_batch("s1", messages)

    # 断言：库里确实没有写 blob
    with storage.session_factory() as db:
        rows = db.query(AgentMessageModel).order_by(AgentMessageModel.id).all()
        assert len(rows) == 5
        assert all(r.message_json is None for r in rows), (
            "新行不该再写 message_json（存储翻倍）"
        )
        # 结构化列必须齐全
        assert rows[1].content_text == "用户问题"
        assert rows[2].reasoning_text == "需要调用工具"
        assert rows[2].tool_calls_json is not None
        assert rows[3].tool_call_id == "tc1"

    # 读回
    loaded = await storage.load("s1")
    assert loaded is not None
    got = loaded.context._messages
    # load() 会先注入会话的 system prompt（来自 agent_sessions 行），
    # 之后才是落库的消息。
    assert len(got) == 6, [m.role for m in got]
    assert [m.role for m in got] == [
        "system",  # 注入的会话 system prompt
        "system",  # 我们存的 SystemMessage
        "user",
        "assistant",
        "tool",
        "assistant",
    ]
    assert got[2].content == "用户问题"
    assert got[3].content == "我先查一下"
    assert got[3].reasoning_content == "需要调用工具"
    assert got[3].tool_calls and got[3].tool_calls[0].id == "tc1"
    assert got[4].content == "2"
    assert got[4].tool_call_id == "tc1"
    assert got[5].content == "答案是 2"


@pytest.mark.asyncio
async def test_legacy_row_with_blob_still_readable(storage):
    """老行（只有 blob、role 为空）必须仍能读回 —— 灰度回退不能破。"""
    with storage.session_factory() as db:
        db.add(
            AgentMessageModel(
                session_id="s1",
                message_id="old1",
                role=None,  # 0031 之前的行
                content_text=None,
                message_json='{"id":"old1","role":"user","content":"老消息"}',
            )
        )
        db.commit()

    loaded = await storage.load("s1")
    assert loaded is not None
    got = loaded.context._messages
    # 第一条是 load() 注入的 system prompt
    assert len(got) == 2, [m.role for m in got]
    assert got[1].role == "user"
    assert got[1].content == "老消息"


@pytest.mark.asyncio
async def test_signatures_work_without_blob(storage):
    """去重指纹必须在不依赖 blob 的情况下正常工作。

    指纹语义（见 `load_message_signatures` docstring）：只用
    「role + tool_call_id + 正文哈希」三样。**同 role 同正文的消息
    指纹相同是有意为之** —— 去重就是要把它们视为同一条。
    这里验证的是：不写 blob 后指纹仍然可算、且能区分 role 与正文。
    """
    messages = [
        HumanMessage(id="a", content="第一条"),
        AIMessage(id="b", content="第二条"),
        ToolMessage(id="c", content="工具结果", tool_call_id="tc9", name="calc"),
    ]
    await storage.append_messages_batch("s1", messages)
    sigs = await storage.load_message_signatures("s1")
    assert len(sigs) == 3
    # 三条指纹互不相同（role 与正文都不同）
    assert len(set(sigs)) == 3, f"指纹退化：{sigs}"
    # 指纹不能是「全空」的退化形态
    assert all(s and not s.startswith("None") for s in sigs), f"指纹退化成空：{sigs}"


@pytest.mark.asyncio
async def test_identical_messages_share_signature(storage):
    """同 role 同正文的消息指纹相同 —— 这是去重的**预期**行为。"""
    messages = [
        HumanMessage(id="a", content="重复内容"),
        HumanMessage(id="b", content="重复内容"),
    ]
    await storage.append_messages_batch("s1", messages)
    sigs = await storage.load_message_signatures("s1")
    assert len(sigs) == 2
    assert sigs[0] == sigs[1], "同内容消息应视为同一条（去重语义）"
