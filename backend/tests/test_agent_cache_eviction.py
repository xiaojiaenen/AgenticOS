"""回归：agent 缓存淘汰时必须关闭 LLM 网关连接池（§5.2）。

背景：企业 Cookie 提供商的缓存键里带 `rotation_bucket = time // 300`，
每 5 分钟必然 miss 一次 → 重建 agent（含新建 `httpx.AsyncClient`
20 连接池 + SSL 上下文）。旧 agent 被 TTLCache 丢弃时**不会**关闭连接池，
`NativeLLMGateway.aclose()` 全仓无调用方 —— 等于每 5 分钟泄漏一个连接池。

为什么用子类而不是 `on_evict=`：当前 cachetools 版本的
`TTLCache.__init__` 没有 `on_evict` 参数（那是 5.x 的 `Cache` 才有）。
覆写 `popitem()` 是唯一能同时覆盖「TTL 过期」与「容量淘汰」的钩子。
"""
from __future__ import annotations

from pathlib import Path



def test_capacity_eviction_triggers_hook():
    from app.services.agent.service import _AgentCache

    evicted = []
    cache = _AgentCache(maxsize=2, ttl=3600, on_evict=lambda k, v: evicted.append(k))
    cache["a"] = 1
    cache["b"] = 2
    cache["c"] = 3  # 容量超限 → 淘汰 a

    assert evicted == ["a"]
    assert list(cache.keys()) == ["b", "c"]


def test_ttl_eviction_triggers_hook():
    """TTL 过期也必须走同一个钩子（这是 popitem 覆写的价值）。"""
    from app.services.agent.service import _AgentCache

    evicted = []
    # timer 返回递增时间，模拟过期
    clock = [0.0]
    cache = _AgentCache(
        maxsize=10, ttl=1, timer=lambda: clock[0], on_evict=lambda k, v: evicted.append(k)
    )
    cache["x"] = 1
    clock[0] = 5.0  # 超过 ttl
    # 触发过期清理：再写一次会调用 expire
    cache["y"] = 2
    assert "x" in evicted


def test_hook_exception_does_not_break_cache():
    """钩子抛异常不能影响缓存语义（清理是尽力而为）。"""
    from app.services.agent.service import _AgentCache

    def boom(k, v):
        raise RuntimeError("boom")

    cache = _AgentCache(maxsize=1, ttl=3600, on_evict=boom)
    cache["a"] = 1
    cache["b"] = 2  # 淘汰 a，钩子抛异常
    assert list(cache.keys()) == ["b"]


def test_close_evicted_agent_handles_sync_and_async():
    """关闭逻辑要同时兼容同步 close 与 async aclose。"""
    from app.services.agent.service import AgentService

    closed = []

    class _SyncLLM:
        def aclose(self):
            closed.append("sync")

    class _AsyncLLM:
        async def aclose(self):
            closed.append("async")

    class _A1:
        llm = _SyncLLM()

    class _A2:
        llm = _AsyncLLM()

    AgentService._close_evicted_agent(("k",), _A1())
    AgentService._close_evicted_agent(("k",), _A2())
    assert "sync" in closed
    assert "async" in closed


def test_close_evicted_agent_without_llm_is_noop():
    from app.services.agent.service import AgentService

    class _NoLLM:
        pass

    # 不该抛
    AgentService._close_evicted_agent(("k",), _NoLLM())


def test_shutdown_closes_all_cached_gateways():
    """源码级：lifespan 的 shutdown 段必须遍历关闭缓存 agent 的网关。"""
    src = (
        Path(__file__).resolve().parents[1] / "app" / "main.py"
    ).read_text(encoding="utf-8")
    idx = src.find("yield")
    assert idx != -1
    tail = src[idx:]
    assert "get_agent_service" in tail
    assert "_agents" in tail
    assert "aclose" in tail
