"""全表审计字段：created_at / updated_at / created_by / updated_by / deleted_at / deleted_by

Revision ID: 0037_audit_columns
Revises: 0036_drop_app_users_password

为全系统软删除与「谁创建/谁改/谁删」铺底。只加列 + 回填，不改变删除语义：

- ``created_at`` / ``updated_at``：缺失的表补上（已有表不动）；
- ``created_by`` / ``updated_by`` / ``deleted_by``：整数用户 id，可为 NULL
  （系统/迁移无可靠来源时留空）；
- ``deleted_at``：NULL = 未删除。阶段二才会让 DELETE 端点写它，并在查询层过滤。

纪律（见 docs/agenticos-db-migration-constraints）：
- 每个 add_column 前先判表存在、判列不存在；MySQL DDL 非事务，失败重跑要能跳过已加列；
- SQLite 用 batch_alter_table；Text 无 server_default（此处无 Text 列）；
- revision id ≤ 32 字符。
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0037_audit_columns"
down_revision: Union[str, None] = "0036_drop_app_users_password"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# 全表清单（63 张）。与 models.py 的 __tablename__ 逐一对应。
TABLES = [
    "users", "user_roles", "user_email_credentials", "auth_sessions",
    "agent_sessions", "agent_usage_events", "agent_tool_configs",
    "agent_profiles", "agent_profile_versions", "agent_run_traces",
    "agent_message_feedbacks", "agent_eval_datasets", "agent_eval_cases",
    "agent_eval_runs", "agent_profile_tools", "skills", "agent_profile_skills",
    "user_installed_agents", "agent_profile_audiences", "agent_messages",
    "agent_approvals", "ppt_artifacts", "mcp_servers",
    "agent_profile_mcp_servers", "video_artifacts", "announcements", "api_keys",
    "website_deploys", "published_items", "website_views", "memories",
    "memory_conversations", "memory_scenarios", "memory_personas",
    "external_systems", "external_user_credentials", "external_apis",
    "external_api_params", "agent_profile_external_systems", "system_settings",
    "knowledge_bases", "kb_documents", "kb_wiki_pages", "kb_wiki_links",
    "kb_chunks", "kb_ingest_tasks", "kb_review_items", "kb_access_control",
    "roles", "casbin_rule", "llm_providers", "llm_provider_credentials",
    "llm_provider_chat_models", "audit_logs", "feedback_issues",
    "feedback_comments", "feedback_votes", "otel_spans", "apps", "app_users",
    "app_access", "app_memberships", "app_records",
]

# 这些表缺 created_at
MISSING_CREATED_AT = {
    "agent_tool_configs", "agent_run_traces", "agent_profile_tools",
    "user_installed_agents", "agent_profile_mcp_servers",
    "external_api_params", "agent_profile_external_systems", "system_settings",
    "kb_wiki_links", "casbin_rule", "llm_provider_credentials", "otel_spans",
    "memory_personas",
}
# 这些表缺 updated_at
MISSING_UPDATED_AT = {
    "user_roles", "auth_sessions", "agent_usage_events", "agent_run_traces",
    "agent_message_feedbacks", "agent_eval_datasets", "agent_eval_cases",
    "agent_eval_runs", "agent_profile_audiences", "agent_messages",
    "agent_approvals", "ppt_artifacts", "video_artifacts", "website_views",
    "memory_conversations", "external_api_params", "kb_wiki_links", "kb_chunks",
    "kb_ingest_tasks", "kb_review_items", "kb_access_control", "casbin_rule",
    "audit_logs", "feedback_comments", "feedback_votes", "app_users",
    "app_access", "app_memberships",
}


def _add_column(table: str, name: str, col: sa.Column) -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table(table):
        return
    if any(c["name"] == name for c in inspector.get_columns(table)):
        return
    with op.batch_alter_table(table) as batch:
        batch.add_column(col)


def upgrade() -> None:
    dt = sa.DateTime(timezone=True)
    uid = sa.Integer()
    for table in TABLES:
        if table in MISSING_CREATED_AT:
            _add_column(table, "created_at", sa.Column("created_at", dt, nullable=True))
        if table in MISSING_UPDATED_AT:
            _add_column(table, "updated_at", sa.Column("updated_at", dt, nullable=True))
        _add_column(table, "created_by", sa.Column("created_by", uid, nullable=True))
        _add_column(table, "updated_by", sa.Column("updated_by", uid, nullable=True))
        _add_column(table, "deleted_at", sa.Column("deleted_at", dt, nullable=True))
        _add_column(table, "deleted_by", sa.Column("deleted_by", uid, nullable=True))

    # 回填：created_at/updated_at 取同表已有时间列的最小值；审计 actor 列无可靠
    # 来源，留 NULL（不猜）。deleted_at 存量已物理删除不可恢复，一律 NULL。
    bind = op.get_bind()
    for table in TABLES:
        inspector = sa.inspect(bind)
        if not inspector.has_table(table):
            continue
        cols = {c["name"] for c in inspector.get_columns(table)}
        if "created_at" in cols and "updated_at" in cols:
            bind.execute(sa.text(
                f"UPDATE {table} SET created_at = COALESCE(created_at, updated_at), "
                f"updated_at = COALESCE(updated_at, created_at) "
                f"WHERE created_at IS NULL OR updated_at IS NULL"
            ))


def downgrade() -> None:
    # 不回删：软删除铺底字段一旦下线，数据不可恢复。
    pass
