"""0046：JSON 列改关联表（用户决策：不兼容老数据，直接重建）

Revision ID: 0046_json_columns_to_tables
Revises: 0045_rebuild_audit_columns

## 背景

用 JSON 列当关系表存的字段，没有外键、没有一致性校验、无法 join，
改一个 ID 要全量重写 JSON：

| 旧字段 | 处置 |
|---|---|
| `memory_scenarios.atom_ids_json` | **直接删** —— 成员关系早已由 `memories.scenario_id` 外键表达（一对多），JSON 只是冗余副本，删前回填 `scenario_id` |
| `agent_profiles.knowledge_base_ids_json` | → `agent_profile_knowledge_bases` |
| `kb_review_items.related_page_ids_json` + `related_document_ids_json` | → `kb_review_item_links` |
| `kb_wiki_pages.sources_json` | → `kb_page_sources` |

（`feedback.context_json` **不改**：它是自由形态属性包 —— page /
session_id / mode / model / trace_id，不是 ID 关系，做成关联表反而要
给每个键建列或退回 EAV，收益为负。）

## 策略

用户已明确授权「不兼容老数据」。但迁移仍**先建表、再尽力回填、最后删列**：

- 回填是廉价的（一次性扫表解析 JSON），保留它让存量环境平滑过渡；
- 回填失败的条目**静默跳过**（脏 JSON 不该阻断整条迁移链）；
- 删列用 `batch_alter_table`（SQLite 需要重建表）。

## 幂等

每步前判「表/列是否存在」。重复执行无副作用。
"""
from __future__ import annotations

import json
from typing import Any, Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0046_json_columns_to_tables"
down_revision: Union[str, None] = "0045_rebuild_audit_columns"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(bind, name: str) -> bool:
    return sa.inspect(bind).has_table(name)


def _columns(bind, table: str) -> set[str]:
    try:
        return {c["name"] for c in sa.inspect(bind).get_columns(table)}
    except Exception:  # noqa: BLE001
        return set()


def _parse_int_list(raw: Any) -> list[int]:
    """尽力把 JSON 解析成 int 列表；脏数据返回空。"""
    if not raw:
        return []
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, TypeError, json.JSONDecodeError):
        return []
    if not isinstance(data, list):
        return []
    out: list[int] = []
    for item in data:
        try:
            out.append(int(item))
        except (ValueError, TypeError):
            continue
    return out


def _create_tables(bind) -> None:
    if not _has_table(bind, "agent_profile_knowledge_bases"):
        op.create_table(
            "agent_profile_knowledge_bases",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column(
                "profile_id", sa.Integer,
                sa.ForeignKey("agent_profiles.id", ondelete="CASCADE"), nullable=False,
            ),
            sa.Column(
                "knowledge_base_id", sa.Integer,
                sa.ForeignKey("knowledge_bases.id", ondelete="CASCADE"), nullable=False,
            ),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint("profile_id", "knowledge_base_id", name="uq_agent_profile_kb"),
        )
        op.create_index("ix_agent_profile_kb_profile_id", "agent_profile_knowledge_bases", ["profile_id"])
        op.create_index("ix_agent_profile_kb_kb_id", "agent_profile_knowledge_bases", ["knowledge_base_id"])

    if not _has_table(bind, "kb_review_item_links"):
        op.create_table(
            "kb_review_item_links",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column(
                "review_item_id", sa.Integer,
                sa.ForeignKey("kb_review_items.id", ondelete="CASCADE"), nullable=False,
            ),
            sa.Column("link_type", sa.String(16), nullable=False, server_default="page"),
            sa.Column("target_id", sa.Integer, nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint("review_item_id", "link_type", "target_id", name="uq_kb_review_item_link"),
        )
        op.create_index("ix_kb_review_item_links_item", "kb_review_item_links", ["review_item_id"])
        op.create_index("ix_kb_review_item_links_target", "kb_review_item_links", ["link_type", "target_id"])

    if not _has_table(bind, "kb_page_sources"):
        op.create_table(
            "kb_page_sources",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column(
                "page_id", sa.Integer,
                sa.ForeignKey("kb_wiki_pages.id", ondelete="CASCADE"), nullable=False,
            ),
            sa.Column("source_type", sa.String(32), nullable=False, server_default="kb_document"),
            sa.Column("source_id", sa.Integer, nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint("page_id", "source_type", "source_id", name="uq_kb_page_source"),
        )
        op.create_index("ix_kb_page_sources_page_id", "kb_page_sources", ["page_id"])
        op.create_index("ix_kb_page_sources_doc", "kb_page_sources", ["source_type", "source_id"])


def _backfill(bind) -> None:
    """把旧 JSON 列里的数据搬进关联表。失败静默跳过。"""

    # memory_scenarios.atom_ids_json：不做新表 —— 成员关系已由
    # memories.scenario_id 外键表达。这里只**补回**历史遗留的缺失关联
    # （老数据可能只写了 JSON 没写外键），然后删列。
    if _has_table(bind, "memory_scenarios") and "atom_ids_json" in _columns(bind, "memory_scenarios"):
        rows = bind.execute(sa.text(
            "SELECT id, atom_ids_json FROM memory_scenarios WHERE atom_ids_json IS NOT NULL"
        )).fetchall()
        for scenario_id, raw in rows:
            for atom_id in _parse_int_list(raw):
                try:
                    bind.execute(sa.text(
                        "UPDATE memories SET scenario_id = :s "
                        "WHERE id = :a AND scenario_id IS NULL"
                    ), {"s": scenario_id, "a": atom_id})
                except Exception:  # noqa: BLE001 —— 悬空 ID 跳过
                    continue

    # agent_profiles.knowledge_base_ids_json → agent_profile_knowledge_bases
    if _has_table(bind, "agent_profiles") and "knowledge_base_ids_json" in _columns(bind, "agent_profiles"):
        rows = bind.execute(sa.text(
            "SELECT id, knowledge_base_ids_json FROM agent_profiles "
            "WHERE knowledge_base_ids_json IS NOT NULL"
        )).fetchall()
        for profile_id, raw in rows:
            for kb_id in _parse_int_list(raw):
                try:
                    bind.execute(sa.text(
                        "INSERT INTO agent_profile_knowledge_bases (profile_id, knowledge_base_id) "
                        "VALUES (:p, :k)"
                    ), {"p": profile_id, "k": kb_id})
                except Exception:  # noqa: BLE001
                    continue

    # kb_review_items.related_page_ids_json / related_document_ids_json → kb_review_item_links
    if _has_table(bind, "kb_review_items"):
        cols = _columns(bind, "kb_review_items")
        for col, link_type in (("related_page_ids_json", "page"), ("related_document_ids_json", "document")):
            if col not in cols:
                continue
            rows = bind.execute(sa.text(
                f"SELECT id, {col} FROM kb_review_items WHERE {col} IS NOT NULL"
            )).fetchall()
            for item_id, raw in rows:
                for target_id in _parse_int_list(raw):
                    try:
                        bind.execute(sa.text(
                            "INSERT INTO kb_review_item_links (review_item_id, link_type, target_id) "
                            "VALUES (:r, :t, :i)"
                        ), {"r": item_id, "t": link_type, "i": target_id})
                    except Exception:  # noqa: BLE001
                        continue

    # kb_wiki_pages.sources_json（["kb_document:3"]）→ kb_page_sources
    if _has_table(bind, "kb_wiki_pages") and "sources_json" in _columns(bind, "kb_wiki_pages"):
        rows = bind.execute(sa.text(
            "SELECT id, sources_json FROM kb_wiki_pages WHERE sources_json IS NOT NULL"
        )).fetchall()
        for page_id, raw in rows:
            try:
                refs = json.loads(raw) if isinstance(raw, str) else raw
            except (ValueError, TypeError, json.JSONDecodeError):
                continue
            if not isinstance(refs, list):
                continue
            for ref in refs:
                if not isinstance(ref, str) or ":" not in ref:
                    continue
                source_type, _, id_part = ref.partition(":")
                try:
                    source_id = int(id_part)
                except (ValueError, TypeError):
                    continue
                try:
                    bind.execute(sa.text(
                        "INSERT INTO kb_page_sources (page_id, source_type, source_id) "
                        "VALUES (:p, :t, :i)"
                    ), {"p": page_id, "t": source_type, "i": source_id})
                except Exception:  # noqa: BLE001
                    continue


def _drop_legacy_columns(bind) -> None:
    """删掉已被关联表取代的 JSON 列。"""
    targets = [
        ("memory_scenarios", "atom_ids_json"),
        ("agent_profiles", "knowledge_base_ids_json"),
        ("kb_review_items", "related_page_ids_json"),
        ("kb_review_items", "related_document_ids_json"),
        ("kb_wiki_pages", "sources_json"),
    ]
    for table, column in targets:
        if not _has_table(bind, table):
            continue
        if column not in _columns(bind, table):
            continue
        try:
            with op.batch_alter_table(table) as batch:
                batch.drop_column(column)
        except Exception as exc:  # noqa: BLE001
            print(f"0046: 跳过 {table}.{column}（{type(exc).__name__}）")


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, "users"):
        # 空库：create_all 会按新模型建表，无需回填
        print("0046: 库为空，跳过（create_all 按新模型建表）")
        return
    _create_tables(bind)
    _backfill(bind)
    _drop_legacy_columns(bind)


def downgrade() -> None:
    """回滚：删关联表。旧 JSON 列无法恢复（数据已迁走，用户授权不兼容）。"""
    bind = op.get_bind()
    for table in (
        "kb_page_sources",
        "kb_review_item_links",
        "agent_profile_knowledge_bases",
    ):
        if _has_table(bind, table):
            op.drop_table(table)
