"""回归：记忆装配必须有时间上限，不能卡住整轮对话。

历史故障（线上实测）：后端重启后的首批对话里，本地 embedding 模型冷启动
让记忆装配耗时数分钟；它发生在 SSE 产出任何事件之前，前端 60s 空闲超时
中断请求 —— 用户看到「发送后没有任何输出就停止，也没有提示」。
"""

import asyncio

from app.services import memory_loadout as m


def test_bounded_returns_empty_on_timeout(monkeypatch):
    async def slow(*args, **kwargs):
        await asyncio.sleep(5)
        return "记忆"

    monkeypatch.setattr(m, "assemble_memory_context", slow)
    assert asyncio.run(m.assemble_memory_context_bounded(1, "q", "ppt", timeout=0.05)) == ""


def test_bounded_passes_through_when_fast(monkeypatch):
    async def fast(*args, **kwargs):
        return "记忆块"

    monkeypatch.setattr(m, "assemble_memory_context", fast)
    assert asyncio.run(m.assemble_memory_context_bounded(1, "q", "general")) == "记忆块"
