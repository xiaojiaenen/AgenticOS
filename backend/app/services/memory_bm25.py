"""BM25 检索：FTS5（SQLite）/ MATCH AGAINST（MySQL）抽象层。

自动按 DATABASE_URL 选择后端：
- sqlite: FTS5 虚拟表 + bm25() 函数
- mysql: FULLTEXT 索引 + MATCH AGAINST
- 其他: 降级到 SQLite FTS5

创建/删除 memory 时应调用 index_document / remove_document 同步维护索引。
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from sqlalchemy import text

from app.db.session import create_db_session, engine

_logger = logging.getLogger("memory_bm25")

# FTS5 查询里必须用双引号包住每个词，否则裸词中的标点会被当成语法符号。
# 用户输入里出现路径（docs/a.md）、URL、引号都很常见，一个 `/` 就能让整条查询
# 报 "fts5: syntax error" —— 表现为这条用户消息的检索静默失败。
_FTS_UNSAFE = re.compile(r'[^\w\u4e00-\u9fff]+', re.UNICODE)


def build_fts5_query(query: str) -> str:
    """把用户输入转成 FTS5 安全的 OR 查询串。

    每个词用双引号包裹并去掉标点；全是标点的输入返回空串（调用方应直接跳过
    检索，而不是把非法查询丢给 SQLite）。
    """
    terms: list[str] = []
    for raw in (query or "").split():
        cleaned = _FTS_UNSAFE.sub(" ", raw).strip()
        # 一个词被清干净后可能碎成多段（如 "docs/a.md" -> "docs a md"）
        for part in cleaned.split():
            if part:
                terms.append(f'"{part}"')
        if len(terms) >= 32:
            break
    return " OR ".join(terms)


def build_like_terms(query: str) -> list[str]:
    """把查询拆成适合 LIKE 子串检索的词：
    - 中文按 2 字滑窗（"喜欢咖啡" → 喜欢/欢咖/咖啡），单字查询保留单字；
    - 英文/数字按空白拆词；
    - 去重保序，最多 10 个。
    """
    q = (query or "").strip()
    if not q:
        return []
    terms: list[str] = []
    for part in re.split(r"\s+", q):
        if not part:
            continue
        if re.search(r"[\u4e00-\u9fff]", part):
            if len(part) <= 2:
                terms.append(part)
            else:
                terms.extend(part[i:i + 2] for i in range(len(part) - 1))
        else:
            terms.append(part)
    seen: set[str] = set()
    out: list[str] = []
    for t in terms:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out[:10]


def _detect_backend() -> str:
    dialect = engine.dialect.name
    if dialect == "sqlite":
        return "sqlite_fts"
    if dialect == "mysql":
        return "mysql_match"
    if dialect in ("postgresql", "postgres"):
        return "postgres_like"
    return "sqlite_fts"


class MemoryBM25Backend:
    """BM25 抽象基类"""

    async def search(
        self,
        user_id: int,
        query: str,
        layers: tuple[str, ...],
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        raise NotImplementedError

    async def rebuild_index(self) -> None:
        """重建索引（首次启动或数据迁移时调用）"""
        raise NotImplementedError

    async def index_document(self, memory_id: int, content: str) -> None:
        """创建/更新 memory 时同步维护 FTS（默认 no-op）。"""

    async def remove_document(self, memory_id: int, content: str | None = None) -> None:
        """删除 memory 时同步清理 FTS（默认 no-op）。"""


class SQLiteFTSBackend(MemoryBM25Backend):
    """SQLite FTS5 虚拟表"""

    _initialized = False

    async def _ensure_index(self) -> None:
        if self._initialized:
            return

        def _run():
            with engine.begin() as conn:
                # 创建 FTS5 虚拟表（external content 模式）
                conn.execute(text("""
                    CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts
                    USING fts5(
                        content,
                        content='memories',
                        content_rowid='id',
                        tokenize='unicode61'
                    )
                """))
                # 首次全量同步（仅未索引的行）
                conn.execute(text("""
                    INSERT INTO memories_fts(rowid, content)
                    SELECT id, content FROM memories
                    WHERE content IS NOT NULL
                      AND id NOT IN (SELECT rowid FROM memories_fts)
                """))
        try:
            await asyncio.to_thread(_run)
            self._initialized = True
        except Exception as e:
            _logger.warning(f"FTS5 索引初始化失败: {e}")
            self._initialized = True  # 避免重复尝试

    async def search(
        self,
        user_id: int,
        query: str,
        layers: tuple[str, ...],
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        await self._ensure_index()

        if not query.strip():
            return []

        # FTS5 查询：使用 OR 提高召回
        fts_query = build_fts5_query(query)
        if not fts_query:
            return []
        layer_params = {f"layer_{i}": layer for i, layer in enumerate(layers)}
        in_clause = ", ".join(f":layer_{i}" for i in range(len(layers)))

        sql = text(f"""
            SELECT m.id, m.content, m.memory_type, m.layer, m.scenario_id,
                   bm25(memories_fts) AS score
            FROM memories_fts
            JOIN memories m ON m.id = memories_fts.rowid
            WHERE memories_fts MATCH :query
              AND m.user_id = :user_id
              AND m.layer IN ({in_clause})
              AND m.deleted_at IS NULL
            ORDER BY score ASC
            LIMIT :limit
        """)

        def _run():
            with create_db_session() as db:
                return db.execute(sql, {
                    "query": fts_query,
                    "user_id": user_id,
                    **layer_params,
                    "limit": limit,
                }).fetchall()

        try:
            rows = await asyncio.to_thread(_run)
            return [{
                "id": r[0], "content": r[1], "memory_type": r[2],
                "layer": r[3], "scenario_id": r[4],
                "score": float(r[5]),
            } for r in rows]
        except Exception as e:
            _logger.warning(f"SQLite FTS5 查询失败: {e}")
            return []

    async def index_document(self, memory_id: int, content: str) -> None:
        """创建/更新时写入 FTS。"""
        await self._ensure_index()
        if not content:
            return

        def _run():
            with engine.begin() as conn:
                # 先删后插，保证重复调用幂等
                try:
                    conn.execute(
                        text(
                            "INSERT INTO memories_fts(memories_fts, rowid, content) "
                            "VALUES('delete', :id, :old)"
                        ),
                        {"id": memory_id, "old": content},
                    )
                except Exception:
                    pass
                conn.execute(
                    text("INSERT INTO memories_fts(rowid, content) VALUES (:id, :content)"),
                    {"id": memory_id, "content": content},
                )

        try:
            await asyncio.to_thread(_run)
        except Exception as e:
            _logger.warning(f"FTS5 index_document 失败 id={memory_id}: {e}")

    async def remove_document(self, memory_id: int, content: str | None = None) -> None:
        """删除时清理 FTS 行。"""
        await self._ensure_index()

        def _run():
            with engine.begin() as conn:
                if content is None:
                    # 尽力：外部内容表可能已无该行，尝试从 memories 读取
                    row = conn.execute(
                        text("SELECT content FROM memories WHERE id = :id"),
                        {"id": memory_id},
                    ).fetchone()
                    content_val = row[0] if row else None
                else:
                    content_val = content
                if content_val:
                    conn.execute(
                        text(
                            "INSERT INTO memories_fts(memories_fts, rowid, content) "
                            "VALUES('delete', :id, :content)"
                        ),
                        {"id": memory_id, "content": content_val},
                    )
                else:
                    # 无 content 时直接按 rowid 删（部分 SQLite 版本支持）
                    try:
                        conn.execute(
                            text("DELETE FROM memories_fts WHERE rowid = :id"),
                            {"id": memory_id},
                        )
                    except Exception:
                        pass

        try:
            await asyncio.to_thread(_run)
        except Exception as e:
            _logger.warning(f"FTS5 remove_document 失败 id={memory_id}: {e}")

    async def rebuild_index(self) -> None:
        def _run():
            with engine.begin() as conn:
                conn.execute(text("DELETE FROM memories_fts"))
                conn.execute(text("""
                    INSERT INTO memories_fts(rowid, content)
                    SELECT id, content FROM memories
                    WHERE content IS NOT NULL
                """))
        try:
            await asyncio.to_thread(_run)
            _logger.info("FTS5 索引已重建")
        except Exception as e:
            _logger.warning(f"FTS5 重建失败: {e}")


class MySQLMatchBackend(MemoryBM25Backend):
    """MySQL FULLTEXT 索引"""

    _initialized = False

    async def _ensure_index(self) -> None:
        if self._initialized:
            return

        def _run():
            with engine.begin() as conn:
                # 检查是否为 MySQL 8+ 且支持 ngram
                try:
                    # 尝试创建 ngram FULLTEXT 索引（支持中文）
                    conn.execute(text(
                        "CREATE FULLTEXT INDEX idx_memories_content_ft_ngram "
                        "ON memories(content) WITH PARSER ngram"
                    ))
                    _logger.info("Created ngram FULLTEXT index for Chinese support")
                except Exception:
                    # 回退到普通 FULLTEXT
                    try:
                        conn.execute(text(
                            "CREATE FULLTEXT INDEX idx_memories_content_ft "
                            "ON memories(content)"
                        ))
                    except Exception:
                        pass  # 已存在
        try:
            await asyncio.to_thread(_run)
            self._initialized = True
        except Exception as e:
            _logger.warning(f"MySQL FULLTEXT 索引创建失败: {e}")
            self._initialized = True

    async def _like_search(
        self, user_id: int, query: str, layers: tuple[str, ...], limit: int = 10
    ) -> list[dict[str, Any]]:
        """FULLTEXT 不可用时的 LIKE 兜底（中文 2 字滑窗）。"""
        terms = build_like_terms(query)
        if not terms:
            return []
        layer_params = {f"layer_{i}": layer for i, layer in enumerate(layers)}
        in_clause = ", ".join(f":layer_{i}" for i in range(len(layers)))
        conds, params = [], {"user_id": user_id, "limit": limit, **layer_params}
        for i, t in enumerate(terms):
            conds.append(f"content LIKE :q{i}")
            params[f"q{i}"] = f"%{t}%"
        sql = text(f"""
            SELECT id, content, memory_type, layer, scenario_id, 1.0 AS score
            FROM memories
            WHERE user_id = :user_id
              AND layer IN ({in_clause})
              AND deleted_at IS NULL
              AND ({' OR '.join(conds)})
            ORDER BY id DESC
            LIMIT :limit
        """)
        def _run():
            with create_db_session() as db:
                return db.execute(sql, params).fetchall()
        try:
            rows = await asyncio.to_thread(_run)
            return [{"id": r[0], "content": r[1], "memory_type": r[2], "layer": r[3],
                     "scenario_id": r[4], "score": float(r[5])} for r in rows]
        except Exception as e:
            _logger.warning(f"MySQL LIKE 回退失败: {e}")
            return []

    async def search(
        self,
        user_id: int,
        query: str,
        layers: tuple[str, ...],
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        await self._ensure_index()

        if not query.strip():
            return []

        # MySQL IN 子句需要单独的参数
        layer_params = {f"layer_{i}": layer for i, layer in enumerate(layers)}
        in_clause = ", ".join(f":layer_{i}" for i in range(len(layers)))

        # 判断查询是否包含中文，中文使用 LIKE 回退
        import re
        has_chinese = bool(re.search(r'[一-鿿]', query))

        if has_chinese:
            # 中文查询：2 字滑窗拆词（整句 ILIKE 命中率太低）
            words = build_like_terms(query)
            if not words:
                return []

            like_conditions = []
            like_params = {}
            for i, word in enumerate(words):
                param_name = f"like_{i}"
                like_conditions.append(f"content LIKE :{param_name}")
                like_params[param_name] = f"%{word}%"

            where_clause = " OR ".join(like_conditions)

            sql = text(f"""
                SELECT id, content, memory_type, layer, scenario_id,
                       1.0 AS score
                FROM memories
                WHERE user_id = :user_id
                  AND layer IN ({in_clause})
                  AND deleted_at IS NULL
                  AND ({where_clause})
                ORDER BY id DESC
                LIMIT :limit
            """)
            params = {
                "user_id": user_id,
                **like_params,
                **layer_params,
                "limit": limit,
            }
        else:
            # 英文查询：使用 FULLTEXT
            sql = text(f"""
                SELECT id, content, memory_type, layer, scenario_id,
                       MATCH(content) AGAINST(:query IN BOOLEAN MODE) AS score
                FROM memories
                WHERE user_id = :user_id
                  AND layer IN ({in_clause})
                  AND deleted_at IS NULL
                  AND MATCH(content) AGAINST(:query IN BOOLEAN MODE)
                ORDER BY score DESC
                LIMIT :limit
            """)
            params = {
                "query": query, "user_id": user_id,
                **layer_params, "limit": limit,
            }

        def _run():
            with create_db_session() as db:
                return db.execute(sql, params).fetchall()

        try:
            rows = await asyncio.to_thread(_run)
            return [{
                "id": r[0], "content": r[1], "memory_type": r[2],
                "layer": r[3], "scenario_id": r[4],
                "score": float(r[5]),
            } for r in rows]
        except Exception as e:
            _logger.warning(f"MySQL FULLTEXT 查询失败，回退 LIKE: {e}")
            return await self._like_search(user_id, query, layers, limit)

    async def rebuild_index(self) -> None:
        # MySQL FULLTEXT 自动维护，无需重建
        pass

    # MySQL FULLTEXT 随行自动维护
    async def index_document(self, memory_id: int, content: str) -> None:
        await self._ensure_index()

    async def remove_document(self, memory_id: int, content: str | None = None) -> None:
        pass


class PostgresLikeBackend(MemoryBM25Backend):
    """PostgreSQL：无 FTS 虚拟表，用 ILIKE 子串匹配（中文按 2 字滑窗拆词）。

    SQLite FTS5 语法（MATCH/memories_fts）在 PG 上必然报错；这里走纯 SQL 子串
    检索，保证记忆召回在 PG 下可用（召回优先，排序用 id 倒序）。
    """

    async def search(self, user_id: int, query: str, layers: tuple[str, ...], limit: int = 10) -> list[dict[str, Any]]:
        terms = build_like_terms(query)
        if not terms:
            return []
        layer_params = {f"layer_{i}": layer for i, layer in enumerate(layers)}
        in_clause = ", ".join(f":layer_{i}" for i in range(len(layers)))
        conds = []
        params: dict[str, Any] = {"user_id": user_id, "limit": limit, **layer_params}
        for i, t in enumerate(terms):
            conds.append(f"content ILIKE :q{i}")
            params[f"q{i}"] = f"%{t}%"
        sql = text(f"""
            SELECT id, content, memory_type, layer, scenario_id, 1.0 AS score
            FROM memories
            WHERE user_id = :user_id
              AND layer IN ({in_clause})
              AND deleted_at IS NULL
              AND ({' OR '.join(conds)})
            ORDER BY id DESC
            LIMIT :limit
        """)

        def _run():
            with create_db_session() as db:
                return db.execute(sql, params).fetchall()

        try:
            rows = await asyncio.to_thread(_run)
            return [{"id": r[0], "content": r[1], "memory_type": r[2], "layer": r[3],
                     "scenario_id": r[4], "score": float(r[5])} for r in rows]
        except Exception as e:
            _logger.warning(f"PostgreSQL 记忆检索失败: {e}")
            return []

    async def rebuild_index(self) -> None:
        pass  # 无索引可重建

    async def index_document(self, memory_id: int, content: str) -> None:
        pass  # 直接查表，无需维护索引

    async def remove_document(self, memory_id: int, content: str | None = None) -> None:
        pass


_backend_singleton: MemoryBM25Backend | None = None


def get_bm25_backend() -> MemoryBM25Backend:
    """获取 BM25 后端单例"""
    global _backend_singleton
    if _backend_singleton is None:
        kind = _detect_backend()
        if kind == "mysql_match":
            _backend_singleton = MySQLMatchBackend()
        elif kind == "postgres_like":
            _backend_singleton = PostgresLikeBackend()
        else:
            _backend_singleton = SQLiteFTSBackend()
    return _backend_singleton
