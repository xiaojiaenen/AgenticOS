"""缓存服务，基于 Redis 实现各种缓存场景。

支持的场景：
1. 输入补全 — Sorted Set 前缀匹配
2. 频率限制 — String INCR + EXPIRE
3. 在线用户 — Set
4. 会话缓存 — Hash
5. 审批队列 — List + Pub/Sub
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from app.core.redis import get_redis, get_redis_sync

_logger = logging.getLogger("cache")


class CacheService:
    """缓存服务"""

    # Redis key 统一前缀
    KEY_PREFIX = "agenticos:"

    def __init__(self):
        self._input_cache_loaded = False

    @classmethod
    def _key(cls, name: str) -> str:
        """添加统一前缀"""
        return f"{cls.KEY_PREFIX}{name}"

    async def load_history_from_db(self) -> None:
        """启动预热：**已停用**（保留空实现以免调用方报错）。

        原实现读全库最近 2000 条消息，把其中**每一个用户**的输入塞进
        ``suggest:global`` 这个全员共享的 Redis key，``/agent/suggest`` 在
        本人历史不足时用它补齐 —— 等于 A 用户的提问原文会成为 B 用户输入框
        的补全建议（跨用户隐私泄漏，且是明文）。

        现在补全只读「本人历史」与「管理员显式维护的词条」，不再从用户
        原文构建全局池。真正的清理见 ``load_history_from_db`` 的调用方
        （app/main.py 的 lifespan）与 ``add_global_input``。
        """
        if self._input_cache_loaded:
            return
        self._input_cache_loaded = True
        _logger.info("全局输入补全预热已停用（避免跨用户原文泄漏）")

    # ============================================================
    # 1. 输入补全 — Sorted Set 前缀匹配
    # ============================================================

    async def add_user_input(self, user_id: int, text: str) -> None:
        """记录用户输入到补全缓存（按标点拆分为短语）"""
        if not text or len(text) < 2:
            return
        redis = get_redis()
        key = self._key(f"suggest:user:{user_id}")
        segments = self._split_segments(text)
        now = time.time()
        # 用时间戳作为 score，便于按时间排序
        mapping = {seg: now for seg in segments}
        if mapping:
            await redis.zadd(key, mapping)
        # 限制每个用户最多 500 条
        await redis.zremrangebyscore(key, 0, now - 30 * 86400)  # 保留 30 天
        count = await redis.zcard(key)
        if count > 500:
            await redis.zremrangebyscore(key, 0, now - 7 * 86400)  # 压缩到 7 天

    async def suggest_input(self, user_id: int, query: str, limit: int = 5) -> list[str]:
        """子串匹配 + 续写预测

        返回格式：原始完整文本（前端从中截取续写部分）
        评分：前缀匹配 > 子串匹配，最近使用 > 早期使用

        当查询包含标点时，取最后一个片段进行匹配。
        例如输入 "帮我写文章，请用" → 用 "请用" 去匹配
        """
        if not query or len(query) < 2:
            return []
        redis = get_redis()
        key = self._key(f"suggest:user:{user_id}")
        items = await redis.zrevrange(key, 0, -1)  # 按时间降序
        # 取最后一个片段作为查询词
        search_query = self._extract_last_segment(query)
        return self._match_and_rank(items, search_query, limit)

    async def add_global_input(self, text: str) -> None:
        """**已停用**：不再把用户原文写入全员共享池。

        保留函数签名只是为了让旧调用点不再 import 失败；调用即 no-op。
        若产品需要"热门输入"，只允许灌入管理员显式维护的词条或脱敏后的
        高频模板，绝不能来自用户原文。
        """
        return

    async def _add_global_input_legacy(self, text: str) -> None:  # pragma: no cover - 保留参考
        """旧实现（仅供对照，禁止重新接线）。"""
        if not text or len(text) < 2:
            return
        redis = get_redis()
        key = self._key("suggest:global")
        segments = self._split_segments(text)
        now = time.time()
        mapping = {seg: now for seg in segments}
        if mapping:
            await redis.zadd(key, mapping)
        # 限制全局最多 2000 条
        count = await redis.zcard(key)
        if count > 2000:
            await redis.zremrangebyscore(key, 0, now - 7 * 86400)

    async def suggest_global(self, query: str, limit: int = 5) -> list[str]:
        """全局子串匹配 + 续写预测

        当查询包含标点时，取最后一个片段进行匹配。
        """
        if not query or len(query) < 2:
            return []
        redis = get_redis()
        key = self._key("suggest:global")
        items = await redis.zrevrange(key, 0, -1)
        search_query = self._extract_last_segment(query)
        return self._match_and_rank(items, search_query, limit)

    @staticmethod
    def _split_segments(text: str) -> list[str]:
        """按标点符号和换行符拆分为短语

        拆分规则：
        - 中文标点：。！？；：、，…—
        - 英文标点：. ! ? ; : , \n
        - 过滤掉长度 < 2 的片段
        - 去除首尾空白
        """
        import re
        # 按中英文标点和换行拆分
        parts = re.split(r'[。！？；：、，…—.!?;:,\n]+', text)
        segments = []
        for part in parts:
            seg = part.strip()
            if len(seg) >= 2:
                segments.append(seg)
        return segments

    @staticmethod
    def _extract_last_segment(text: str) -> str:
        """从查询文本中提取最后一个片段作为搜索词

        例如：
        - "帮我写文章，请用" → "请用"
        - "你好世界" → "你好世界"（无标点，返回原文）
        - "Hello, world" → "world"
        """
        import re
        # 按中英文标点和换行拆分
        parts = re.split(r'[。！？；：、，…—.!?;:,\n]+', text)
        # 取最后一个非空片段
        for part in reversed(parts):
            seg = part.strip()
            if len(seg) >= 1:
                return seg
        return text

    @staticmethod
    def _match_and_rank(items: list[str], query: str, limit: int) -> list[str]:
        """子串匹配 + 评分排序

        评分规则：
        - 前缀匹配：1.0 分（用户输入是文本开头）
        - 子串匹配：0.7 分（用户输入在文本中间）
        - 位置靠前加分：匹配位置越靠前，分越高
        """
        query_lower = query.lower()
        scored: list[tuple[str, float]] = []

        for text in items:
            text_lower = text.lower()
            idx = text_lower.find(query_lower)
            if idx < 0:
                continue
            # 前缀匹配得 1.0，子串匹配得 0.7，位置越靠前越高
            base_score = 1.0 if idx == 0 else 0.7
            # 位置惩罚：每偏移一个字符扣 0.02
            pos_penalty = min(idx * 0.02, 0.3)
            score = base_score - pos_penalty
            scored.append((text, score))

        # 按分数降序，同分按长度升序（短的优先）
        scored.sort(key=lambda x: (-x[1], len(x[0])))
        return [text for text, _ in scored[:limit]]

    # ============================================================
    # 3. 在线用户 — Sorted Set（score=最近心跳时间戳）
    # ============================================================
    # 用有序集合而非普通 Set：Set 成员不会随 TTL 过期，会留下「假在线」。
    # 这里 score 存心跳时间，读取时只取 now-ONLINE_WINDOW 内的成员并顺手
    # 清理过期项，保证「当前在线」准确且自清理。MemoryRedis 与真实 Redis
    # 都支持 zadd/zrangebyscore/zremrangebyscore。

    ONLINE_WINDOW_SECONDS = 300

    async def user_online(self, user_id: int) -> None:
        """刷新用户在线心跳（5 分钟窗口）。"""
        redis = get_redis()
        await redis.zadd(self._key("online:users"), {str(user_id): time.time()})

    async def user_offline(self, user_id: int) -> None:
        """标记用户离线（登出时调用）。"""
        redis = get_redis()
        await redis.zrem(self._key("online:users"), str(user_id))

    async def get_online_users(self) -> set[str]:
        """返回窗口内有心跳的用户 id 集合，并清理过期成员。"""
        redis = get_redis()
        now = time.time()
        cutoff = now - self.ONLINE_WINDOW_SECONDS
        await redis.zremrangebyscore(self._key("online:users"), 0, cutoff)
        members = await redis.zrangebyscore(self._key("online:users"), cutoff, now)
        return set(members)

    async def get_online_count(self) -> int:
        """窗口内在线用户数。"""
        return len(await self.get_online_users())

    # 会话缓存 / 审批队列方法已删除（2026-12-04，§5.1）：
    # `cache_session` / `get_cached_session` / `invalidate_session_cache` /
    # `push_approval` / `pop_approval` 全仓零调用方。会话持久化早已由
    # `session_storage`（DB）承担，审批队列走 `ApprovalManager`（Redis
    # pub/sub + DB 审计）。其中 `pop_approval` 还是非原子的
    # lrange+ltrim（并发下会丢或重复弹）。

    # ============================================================
    # 4. 通用工具
    # ============================================================

    async def cache_json(self, key: str, data: Any, ttl: int = 300) -> None:
        """缓存 JSON 数据"""
        redis = get_redis()
        await redis.set(self._key(key), json.dumps(data, ensure_ascii=False), ex=ttl)

    async def get_cached_json(self, key: str) -> Any | None:
        """获取缓存的 JSON 数据"""
        redis = get_redis()
        raw = await redis.get(self._key(key))
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return None

    # ---- 通用 get-or-set（同步上下文用，M6-A4 dashboard 统计缓存） ----

    @classmethod
    def build_cache_key(cls, namespace: str, *parts: Any) -> str:
        """拼装缓存 key。

        参数顺序稳定（先命名空间再维度），调用方负责保证唯一性维度
        （如 user_id + 查询参数），避免跨用户串数据。
        """
        suffix = ":".join(str(p) for p in parts)
        return f"{cls.KEY_PREFIX}{namespace}:{suffix}"

    def get_or_set_json_sync(
        self,
        key: str,
        producer: Any,
        *,
        ttl: int = 30,
    ) -> Any:
        """读缓存 → 未命中则调用 ``producer()`` 计算并回写。

        同步版本：dashboard 端点是 ``def``（跑在线程池里），无法 await 异步
        Redis 客户端，因此走 ``get_redis_sync()``。

        降级语义：Redis 未配置 / 连接失败 / 读写异常时**直接旁路**返回
        ``producer()`` 的结果，不抛错、不写缓存 —— 缓存不可用不应让接口 500。
        """
        client = get_redis_sync()
        if client is None:
            return producer()

        try:
            raw = client.get(key)
            if raw is not None:
                return json.loads(raw)
        except Exception as e:  # noqa: BLE001 —— 缓存故障一律旁路
            _logger.warning("Cache read bypassed for %s: %s", key, e)

        value = producer()

        try:
            client.set(key, json.dumps(value, ensure_ascii=False, default=str), ex=ttl)
        except Exception as e:  # noqa: BLE001 —— 回写失败不影响本次响应
            _logger.warning("Cache write bypassed for %s: %s", key, e)

        return value

    def invalidate_prefix_sync(self, prefix: str) -> None:
        """按前缀批量失效（同步上下文）。Redis 不可用时静默跳过。"""
        client = get_redis_sync()
        if client is None:
            return
        try:
            for key in client.scan_iter(match=f"{prefix}*", count=200):
                client.delete(key)
        except Exception as e:  # noqa: BLE001
            _logger.warning("Cache invalidation failed for prefix %s: %s", prefix, e)

    # ---- 验证码 ----

    async def set_verify_code(self, email: str, purpose: str, code: str, ttl: int = 300) -> None:
        """存储验证码，默认 5 分钟过期"""
        redis = get_redis()
        key = self._key(f"verify:{purpose}:{email}")
        val = code if isinstance(code, bytes) else code.encode()
        await redis.set(key, val, ex=ttl)

    async def get_verify_code(self, email: str, purpose: str) -> str | None:
        """获取验证码"""
        redis = get_redis()
        key = self._key(f"verify:{purpose}:{email}")
        raw = await redis.get(key)
        if raw is None:
            return None
        return raw.decode() if isinstance(raw, bytes) else raw

    async def delete_verify_code(self, email: str, purpose: str) -> None:
        """验证成功后删除验证码"""
        redis = get_redis()
        key = self._key(f"verify:{purpose}:{email}")
        await redis.delete(key)

    async def check_verify_send_rate(self, email: str, purpose: str) -> bool:
        """检查验证码发送频率，每分钟最多 1 次。返回 True 表示可以发送"""
        redis = get_redis()
        key = self._key(f"verify:rate:{purpose}:{email}")
        # nx=True 只在 key 不存在时设置，ex=60 60秒过期
        result = await redis.set(key, b"1", ex=60, nx=True)
        return result is not None


# 全局单例（线程安全）
from app.core.singleton import ThreadSafeSingleton

_cache_service_singleton = ThreadSafeSingleton(CacheService)


def get_cache_service() -> CacheService:
    """获取缓存服务单例"""
    return _cache_service_singleton.get()
