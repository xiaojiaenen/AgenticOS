"""登录/注册限流 — Redis 原子固定窗口实现。

取代旧的 ``AuthRateLimitModel``（MySQL 行级状态机）实现，消除先读后写竞态：

- 计数：``INCR`` 固定窗口计数 key，首次（返回 1）立刻 ``EXPIRE window_seconds``；
  达到 ``auth_rate_limit_max_attempts`` 后写封禁 key（TTL = ``auth_rate_limit_block_seconds``）。
- 封禁期内请求：直接拒绝并返回封禁剩余时间（向上取整到分钟，与旧行为一致）。
- 维度：沿用旧实现的 key 组合方式 ``{scope}:{email}:{ip}``（email 与 IP 组合为
  一个 key，而非两个独立计数），保证外部行为等价。
- Redis 不可用（REDIS_URL 未配置 / 连接失败 / 运行中连接断开）时降级为进程内
  ``threading.Lock`` 保护的计数表，开发/测试环境功能不变。

注意：调用点位于同步上下文（AuthService 在 ``asyncio.to_thread``/线程池中执行），
因此这里使用 ``app.core.redis.get_redis_sync()`` 提供的同步客户端。
"""

from __future__ import annotations

import fnmatch
import logging
import threading
import time

from app.core.config import Settings
from app.core.redis import get_redis_sync

_logger = logging.getLogger(__name__)

_COUNT_PREFIX = "auth:ratelimit:count:"
_BLOCK_PREFIX = "auth:ratelimit:block:"

# ---------------------------------------------------------------------------
# 限流降级 metrics（3.3 P0：并发闸 Redis 故障静默超发 → 加超发指标 + 告警）
#
# 「超发」口径：Redis 不可用期间走进程内 fallback 的计数，在多实例部署下
# 各进程独立计数 —— 实际放行量可能超过配置的 limit。这里把每次降级
# 自增计数并按间隔打 WARNING（同 key 节流，不打爆日志），累计值暴露在
# ``/health/components``（依赖级探针）供运维看板读取。
# ---------------------------------------------------------------------------

_degrade_lock = threading.Lock()
_degrade_stats: dict[str, dict[str, float]] = {}
_DEGRADE_LOG_INTERVAL_S = 60.0


def _record_degrade(op: str, error: Exception) -> None:
    """记录一次 Redis 限流降级（进程内计数 + 节流告警）。"""
    now = time.time()
    with _degrade_lock:
        entry = _degrade_stats.setdefault(op, {"count": 0.0, "last_log": 0.0})
        entry["count"] = int(entry["count"]) + 1
        should_log = (now - entry["last_log"]) >= _DEGRADE_LOG_INTERVAL_S
        if should_log:
            entry["last_log"] = now
    # 日志在锁外打（避免长 IO 持锁）
    if should_log:
        _logger.warning(
            "限流降级告警 [%s]：Redis 不可用已累计 %d 次降级（多实例部署下进程内计数会超发，"
            "请检查 Redis 连接）。最近错误: %s",
            op, int(entry["count"]), error,
        )


def get_degrade_stats() -> dict[str, int]:
    """限流降级累计计数（/health/components 消费）。"""
    with _degrade_lock:
        return {op: int(s["count"]) for op, s in _degrade_stats.items()}


def rate_limit_key(scope: str, *, email: str | None = None, client_ip: str | None = None) -> str:
    """单维度 key（保留给外部调用/兼容旧格式）：``{scope}:{email}:{ip}``。

    限流本身**不再用这个**（见 `_keys` 的双维度说明）。
    """
    normalized_ip = (client_ip or "unknown").strip().lower() or "unknown"
    normalized_email = (email or "").strip().lower()
    return f"{scope}:{normalized_email}:{normalized_ip}"


def _dimension_keys(
    scope: str, *, email: str | None = None, client_ip: str | None = None
) -> list[tuple[str, str]]:
    """返回 [(count_key, block_key), ...]，**每个维度一组**（P1-5）。

    为什么拆维度：旧实现把 email 与 IP 拼成**一个** key
    ``{scope}:{email}:{ip}``，于是：

    - 同一 email 从 N 个 IP 爆破 → 每个 IP 各算一个 key，**限流形同失效**
    - 同一 IP 撞 N 个 email → 每个 email 各算一个 key，**撞库不被拦**

    两种都是真实的攻击形态，而旧 key 同时漏掉两边。现在拆成：
    - **email 维度**：拦住"盯住一个账号猛试"
    - **IP 维度**：拦住"一个来源撞很多账号"

    任一维度超限即拒绝（`check_rate_limit` 取最大剩余封禁时间）。
    """
    keys: list[tuple[str, str]] = []
    normalized_email = (email or "").strip().lower()
    normalized_ip = (client_ip or "unknown").strip().lower() or "unknown"
    if normalized_email:
        k = f"{scope}:email:{normalized_email}"
        keys.append((_COUNT_PREFIX + k, _BLOCK_PREFIX + k))
    # IP 维度始终参与：即使没带 email（注册/重置密码）也要防单来源刷
    k_ip = f"{scope}:ip:{normalized_ip}"
    keys.append((_COUNT_PREFIX + k_ip, _BLOCK_PREFIX + k_ip))
    return keys


def _keys(scope: str, *, email: str | None = None, client_ip: str | None = None) -> tuple[str, str]:
    """兼容旧签名：返回**第一个**维度的 (count, block)。仅内部旧调用点使用。"""
    return _dimension_keys(scope, email=email, client_ip=client_ip)[0]


class _MemoryRateLimitStore:
    """进程内限流存储（Redis 不可用时的 fallback）。

    threading.Lock 保证 INCR 语义的原子性；过期条目在写入时惰性清理。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # counter key -> (count, expires_at epoch seconds)
        self._counters: dict[str, tuple[int, float]] = {}
        # block key -> block_until epoch seconds
        self._blocks: dict[str, float] = {}

    def _purge_locked(self, now: float) -> None:
        for k in [k for k, (_, exp) in self._counters.items() if exp <= now]:
            del self._counters[k]
        for k in [k for k, until in self._blocks.items() if until <= now]:
            del self._blocks[k]

    def incr_and_maybe_block(
        self, count_key: str, block_key: str, *, window_seconds: int, max_attempts: int, block_seconds: int
    ) -> int:
        now = time.time()
        with self._lock:
            self._purge_locked(now)
            count, expires_at = self._counters.get(count_key, (0, 0.0))
            if expires_at <= now:
                count = 0
                expires_at = now + window_seconds
            count += 1
            self._counters[count_key] = (count, expires_at)
            if count >= max_attempts:
                self._blocks[block_key] = now + block_seconds
            return count

    def blocked_remaining(self, block_key: str) -> int:
        now = time.time()
        with self._lock:
            until = self._blocks.get(block_key, 0.0)
            if until > now:
                return int(until - now)
            self._blocks.pop(block_key, None)
            return 0

    def clear(self, count_key: str, block_key: str) -> None:
        with self._lock:
            self._counters.pop(count_key, None)
            self._blocks.pop(block_key, None)

    def clear_pattern(self, pattern: str) -> None:
        with self._lock:
            now = time.time()
            self._purge_locked(now)
            for k in [k for k in self._counters if fnmatch.fnmatch(k, pattern)]:
                del self._counters[k]
            for k in [k for k in self._blocks if fnmatch.fnmatch(k, pattern)]:
                del self._blocks[k]


_memory = _MemoryRateLimitStore()


# ---------------------------------------------------------------------------
# 通用固定窗口频控（按主体计数），与上面登录限流的语义不同：
# 登录限流是「失败 N 次 → 封禁期」；这里是「窗口内配额 → 超了等窗口滚动」，
# 用于一般端点的频率防护（如 /agent/stream 的每用户运行频率）。
# ---------------------------------------------------------------------------

_window_mem_lock = threading.Lock()
_window_mem: dict[tuple[str, str], tuple[float, int]] = {}


def check_window_quota(
    scope: str,
    subject: str,
    *,
    limit: int,
    window_seconds: int,
) -> tuple[bool, int]:
    """固定窗口频控：返回 (是否放行, 窗口重置剩余秒数)。

    Redis 路径：``INCR`` + 首次 ``EXPIRE NX``，计数即窗口起点，窗口自然滚动。
    与登录限流一样走同步客户端（调用点可能在线程池里）。Redis 不可用时降级
    进程内计数 —— 单进程语义，好过完全没有频控（多 worker 部署下仅近似）。
    """
    if limit <= 0 or window_seconds <= 0:
        return True, 0
    key = f"rl:{scope}:{subject}"
    client = get_redis_sync()
    if client is not None:
        try:
            pipe = client.pipeline()
            pipe.incr(key)
            pipe.expire(key, window_seconds, nx=True)
            count, _ = pipe.execute()
            ttl = client.ttl(key)
            reset_in = ttl if isinstance(ttl, int) and ttl > 0 else window_seconds
            return int(count) <= limit, reset_in
        except Exception as e:  # 连接中断 → 降级进程内计数
            _record_degrade("window_quota", e)
            _logger.warning("Redis 窗口频控失败: %s，使用进程内 fallback", e)
            _set_sync_client_unusable()
    now = time.time()
    with _window_mem_lock:
        start, count = _window_mem.get((scope, subject), (now, 0))
        if now - start >= window_seconds:
            start, count = now, 0
        count += 1
        _window_mem[(scope, subject)] = (start, count)
    return count <= limit, max(0, int(window_seconds - (now - start)))


def check_rate_limit(
    settings: Settings, scope: str, *, email: str | None = None, client_ip: str | None = None
) -> int:
    """检查是否处于封禁期。返回**最长**剩余秒数（0 表示放行）。

    任一维度被封禁即视为封禁（P1-5 双维度）。
    """
    remaining = 0
    client = get_redis_sync()
    for _, block_key in _dimension_keys(scope, email=email, client_ip=client_ip):
        if client is not None:
            try:
                ttl = client.ttl(block_key)
                if isinstance(ttl, int) and ttl > 0:
                    remaining = max(remaining, ttl)
                continue
            except Exception as e:  # 连接中断 → 降级进程内计数
                _record_degrade("blocked_check", e)
                _logger.warning("Redis 限流查询失败: %s，使用进程内 fallback", e)
                _set_sync_client_unusable()
                client = None
        remaining = max(remaining, _memory.blocked_remaining(block_key))
    return remaining


def record_failed_attempt(
    settings: Settings, scope: str, *, email: str | None = None, client_ip: str | None = None
) -> None:
    """记录一次失败尝试；**每个维度各自**累计，任一达上限即封禁该维度。"""
    client = get_redis_sync()
    for count_key, block_key in _dimension_keys(scope, email=email, client_ip=client_ip):
        if client is not None:
            try:
                count = client.incr(count_key)
                if count == 1:
                    # 仅首个进入窗口的请求设置 TTL，固定窗口由此自然滚动
                    client.expire(count_key, settings.auth_rate_limit_window_seconds)
                if count >= settings.auth_rate_limit_max_attempts:
                    client.set(block_key, "1", ex=settings.auth_rate_limit_block_seconds)
                continue
            except Exception as e:
                _record_degrade("block_write", e)
                _logger.warning("Redis 限流写入失败: %s，使用进程内 fallback", e)
                _set_sync_client_unusable()
                client = None
        _memory.incr_and_maybe_block(
            count_key,
            block_key,
            window_seconds=settings.auth_rate_limit_window_seconds,
            max_attempts=settings.auth_rate_limit_max_attempts,
            block_seconds=settings.auth_rate_limit_block_seconds,
        )


def clear_rate_limit(
    settings: Settings, scope: str, *, email: str | None = None, client_ip: str | None = None
) -> None:
    """成功登录/注册后清除该次尝试涉及的**所有**维度计数与封禁。

    只清 email 维度会让 IP 维度残留：用户输错几次后成功登录，
    下次再输错一次就被封 —— 体验上像"莫名其妙被锁"。
    """
    client = get_redis_sync()
    for count_key, block_key in _dimension_keys(scope, email=email, client_ip=client_ip):
        if client is not None:
            try:
                client.delete(count_key, block_key)
                continue
            except Exception as e:
                _record_degrade("clear", e)
                _logger.warning("Redis 限流清除失败: %s，使用进程内 fallback", e)
                _set_sync_client_unusable()
                client = None
        _memory.clear(count_key, block_key)


def clear_rate_limit_by_email(settings: Settings, scope: str, *, email: str) -> None:
    """按 email 前缀清除所有 IP 维度的限流状态（管理端解封用户时使用）。"""
    normalized_email = (email or "").strip().lower()
    # 双维度 key 格式（P1-5）：{scope}:email:{email}；旧格式
    # {scope}:{email}:{ip} 也要一起清，避免升级后残留的封禁解不掉。
    count_pattern = f"{_COUNT_PREFIX}{scope}:email:{normalized_email}"
    block_pattern = f"{_BLOCK_PREFIX}{scope}:email:{normalized_email}"
    legacy_count_pattern = f"{_COUNT_PREFIX}{scope}:{normalized_email}:*"
    legacy_block_pattern = f"{_BLOCK_PREFIX}{scope}:{normalized_email}:*"
    client = get_redis_sync()
    if client is not None:
        try:
            count_keys = list(client.scan_iter(match=count_pattern))
            block_keys = list(client.scan_iter(match=block_pattern))
            # 旧格式（{scope}:{email}:{ip}）残留也要清，否则升级后
            # 老封禁记录永远解不掉（管理端"解封"点了没反应）。
            count_keys += list(client.scan_iter(match=legacy_count_pattern))
            block_keys += list(client.scan_iter(match=legacy_block_pattern))
            keys = count_keys + block_keys
            if keys:
                client.delete(*keys)
            return
        except Exception as e:
            _record_degrade("clear_by_email", e)
            _logger.warning("Redis 限流按邮箱清除失败: %s，使用进程内 fallback", e)
            _set_sync_client_unusable()
    _memory.clear_pattern(count_pattern)
    _memory.clear_pattern(block_pattern)
    _memory.clear_pattern(legacy_count_pattern)
    _memory.clear_pattern(legacy_block_pattern)


def _set_sync_client_unusable() -> None:
    """Redis 连接已中断：标记同步客户端需重建，避免每次请求都白等超时。

    下次 ``get_redis_sync()`` 会重新尝试建连。
    """
    import app.core.redis as redis_module

    redis_module.mark_sync_client_unusable()
