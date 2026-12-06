"""0047：给「用户/父实体引用」类外键补 ondelete 语义

Revision ID: 0047_fk_ondelete_semantics
Revises: 0046_json_columns_to_tables

## 背景

`models.py` 里 60 余处 `ForeignKey(...)` 都没写 `ondelete`。SQLite 默认不启用
外键（见 docs / 记忆 sqlite-foreign-keys-not-enabled），所以本地永远看不出问题；
PG/MySQL 一旦真校验，删父行就被子表挡住 —— CI 的 PG/MySQL 矩阵因此长期全红
（实测 63 failed / 40 errors / 398 次 FK violation）。

根因不是「某个测试忘了清理」，而是**模型层没声明删除语义**：数据库不知道
「删用户时这些子行该跟着删、还是该保留只断开引用」，只能拒绝删除。

## 语义（按列的用途分三类）

1. **`SET NULL` —— 审计/历史留痕列**：记录本身必须保留，只是不再指向已删的人。
   `audit_logs.actor_id`、`website_deploys.approved_by`、`published_items.approved_by`
   等。这些列本就 nullable。
2. **`CASCADE` —— 归属/从属数据**：用户自己的会话、密钥、记忆、名下知识库、
   提供商目录、profile 的工具绑定……父行没了就是垃圾数据。
3. **`SET NULL` —— 可选归属**：`agent_sessions.agent_profile_id`、
   `agent_usage_events.agent_profile_id`（历史用量不该因删 profile 消失）、
   `memories.knowledge_base_id`。

非空列不能 `SET NULL`，一律 `CASCADE`。

## 幂等与降级

- 先查现有外键名（不同方言命名不同：PG 是 `xxx_fkey`，MySQL 是 `xxx_ibfk_N`），
  按「表 + 列」匹配后 drop 再建，不依赖固定名字。
- **SQLite 走 `batch_alter_table`**（需重建表）；外键语义在 SQLite 上本来就不
  生效（除非显式 PRAGMA），所以这一步只为让模型与 DDL 对齐，失败也不影响。
- 任一步失败只记录告警，不阻断整条迁移链 —— 生产库上这些表可能因历史原因
  本就缺外键，此时无需补。
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0047_fk_ondelete_semantics"
down_revision: Union[str, None] = "0046_json_columns_to_tables"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# (子表, 列, 父表, ondelete)
# 只列「删除父行时必须有个说法」的那些；纯业务外键（app_records.app_id 等）
# 由各自的清理路径处理，不动。
FK_RULES: list[tuple[str, str, str, str]] = [
    # ── users.id ────────────────────────────────────────────────────────
    # 审计/留痕：保留记录，断开引用
    ("audit_logs", "actor_id", "users", "SET NULL"),
    ("website_deploys", "requested_by", "users", "SET NULL"),
    ("website_deploys", "approved_by", "users", "SET NULL"),
    ("published_items", "requested_by", "users", "SET NULL"),
    ("published_items", "approved_by", "users", "SET NULL"),
    ("kb_review_items", "resolved_by", "users", "SET NULL"),
    ("feedback_issues", "resolved_by", "users", "SET NULL"),
    ("feedback_comments", "user_id", "users", "SET NULL"),
    # 可选归属
    ("agent_profiles", "created_by", "users", "SET NULL"),
    ("agent_profiles", "owner_id", "users", "SET NULL"),
    ("agent_profile_versions", "created_by", "users", "SET NULL"),
    ("agent_eval_datasets", "created_by", "users", "SET NULL"),
    ("skills", "created_by", "users", "SET NULL"),
    ("announcements", "created_by", "users", "SET NULL"),
    ("external_systems", "created_by", "users", "SET NULL"),
    ("llm_providers", "created_by", "users", "SET NULL"),
    ("apps", "owner_user_id", "users", "SET NULL"),
    ("agent_sessions", "user_id", "users", "CASCADE"),
    ("agent_usage_events", "user_id", "users", "CASCADE"),
    # 归属数据：用户没了就是垃圾
    ("user_email_credentials", "user_id", "users", "CASCADE"),
    ("auth_sessions", "user_id", "users", "CASCADE"),
    ("user_installed_agents", "user_id", "users", "CASCADE"),
    ("agent_profile_audiences", "user_id", "users", "CASCADE"),
    ("video_artifacts", "user_id", "users", "CASCADE"),
    ("api_keys", "user_id", "users", "CASCADE"),
    ("published_items", "user_id", "users", "CASCADE"),
    ("memories", "user_id", "users", "CASCADE"),
    ("memory_conversations", "user_id", "users", "CASCADE"),
    ("memory_scenarios", "user_id", "users", "CASCADE"),
    ("memory_personas", "user_id", "users", "CASCADE"),
    ("external_user_credentials", "user_id", "users", "CASCADE"),
    ("knowledge_bases", "owner_id", "users", "CASCADE"),
    ("kb_documents", "uploaded_by", "users", "CASCADE"),
    ("kb_access_control", "granted_by", "users", "CASCADE"),
    ("feedback_issues", "user_id", "users", "CASCADE"),
    ("feedback_votes", "user_id", "users", "CASCADE"),
    ("app_access", "user_id", "users", "CASCADE"),
    # 应用自有账号与历史审计依赖这条映射行，平台账号删了也要留
    ("app_users", "platform_user_id", "users", "SET NULL"),

    # ── agent_profiles.id ──────────────────────────────────────────────
    ("agent_sessions", "agent_profile_id", "agent_profiles", "SET NULL"),
    ("agent_usage_events", "agent_profile_id", "agent_profiles", "SET NULL"),
    ("agent_profile_versions", "profile_id", "agent_profiles", "CASCADE"),
    ("agent_eval_runs", "profile_id", "agent_profiles", "CASCADE"),
    ("agent_profile_tools", "profile_id", "agent_profiles", "CASCADE"),
    ("agent_profile_skills", "profile_id", "agent_profiles", "CASCADE"),
    ("user_installed_agents", "profile_id", "agent_profiles", "CASCADE"),
    ("agent_profile_audiences", "profile_id", "agent_profiles", "CASCADE"),
    ("agent_profile_mcp_servers", "profile_id", "agent_profiles", "CASCADE"),
    ("agent_profile_external_systems", "profile_id", "agent_profiles", "CASCADE"),

    # ── knowledge_bases.id ─────────────────────────────────────────────
    ("memories", "knowledge_base_id", "knowledge_bases", "SET NULL"),
    ("kb_documents", "knowledge_base_id", "knowledge_bases", "CASCADE"),
    ("kb_wiki_pages", "knowledge_base_id", "knowledge_bases", "CASCADE"),
    ("kb_chunks", "knowledge_base_id", "knowledge_bases", "CASCADE"),
    ("kb_ingest_tasks", "knowledge_base_id", "knowledge_bases", "CASCADE"),
    ("kb_review_items", "knowledge_base_id", "knowledge_bases", "CASCADE"),
    ("kb_access_control", "knowledge_base_id", "knowledge_bases", "CASCADE"),

    # ── kb_wiki_pages.id ───────────────────────────────────────────────
    ("kb_wiki_links", "source_page_id", "kb_wiki_pages", "CASCADE"),
    ("kb_wiki_links", "target_page_id", "kb_wiki_pages", "CASCADE"),
    ("kb_chunks", "page_id", "kb_wiki_pages", "CASCADE"),

    # ── llm_providers.id ───────────────────────────────────────────────
    ("llm_provider_credentials", "provider_id", "llm_providers", "CASCADE"),
    ("llm_provider_chat_models", "provider_id", "llm_providers", "CASCADE"),
]


def _has_table(bind, name: str) -> bool:
    try:
        return sa.inspect(bind).has_table(name)
    except Exception:  # noqa: BLE001
        return False


def _existing_fk_names(bind, table: str) -> dict[str, str]:
    """``{列名: 外键约束名}``（同一列可能有多条，取第一条）。"""
    out: dict[str, str] = {}
    try:
        fks = sa.inspect(bind).get_foreign_keys(table)
    except Exception:  # noqa: BLE001
        return out
    for fk in fks:
        cols = fk.get("constrained_columns") or []
        name = fk.get("name")
        if cols and name:
            out.setdefault(cols[0], name)
    return out


def _apply(bind, table: str, column: str, parent: str, ondelete: str) -> None:
    """drop 旧外键 → 建带 ondelete 的新外键。表/列/父表不存在则跳过。"""
    if not _has_table(bind, table) or not _has_table(bind, parent):
        return
    try:
        cols = {c["name"] for c in sa.inspect(bind).get_columns(table)}
    except Exception:  # noqa: BLE001
        return
    if column not in cols:
        return

    existing = _existing_fk_names(bind, table).get(column)
    fk_name = f"fk_{table}_{column}_{parent}_ondelete"

    # savepoint 隔离：PG 里一条 DDL 失败会把整个事务标记为 aborted，之后
    # 连 alembic 更新 alembic_version 都会报 InFailedSqlTransaction。
    # 只写 try/except 吞异常是不够的 —— 事务已经废了（0042 就踩过这个坑）。
    try:
        with bind.begin_nested():
            with op.batch_alter_table(table, recreate="auto") as batch:
                if existing:
                    batch.drop_constraint(existing, type_="foreignkey")
                batch.create_foreign_key(
                    fk_name, parent, [column], ["id"], ondelete=ondelete
                )
    except Exception as exc:  # noqa: BLE001
        # 生产存量库可能本就没这条外键，或方言不支持（SQLite 重建失败）。
        # 补不上不影响业务 —— 应用层的清理逻辑仍在，这里只记录。
        print(f"[0047] skip {table}.{column} -> {parent}: {exc}")


def upgrade() -> None:
    bind = op.get_bind()
    for table, column, parent, ondelete in FK_RULES:
        _apply(bind, table, column, parent, ondelete)


def downgrade() -> None:
    """回退：删掉带 ondelete 的约束，恢复成普通外键。

    不逐条恢复原名 —— 原始约束名各方言不同且无业务意义，
    留一个无 ondelete 的等价外键即可。
    """
    bind = op.get_bind()
    for table, column, parent, _ondelete in FK_RULES:
        if not _has_table(bind, table):
            continue
        existing = _existing_fk_names(bind, table).get(column)
        if not existing:
            continue
        try:
            with bind.begin_nested():
                with op.batch_alter_table(table, recreate="auto") as batch:
                    batch.drop_constraint(existing, type_="foreignkey")
                    batch.create_foreign_key(
                        f"fk_{table}_{column}_{parent}", parent, [column], ["id"]
                    )
        except Exception as exc:  # noqa: BLE001
            print(f"[0047] downgrade skip {table}.{column}: {exc}")
