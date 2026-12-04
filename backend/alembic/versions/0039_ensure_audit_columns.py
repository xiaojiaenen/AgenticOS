"""补齐审计列（0037 的 MISSING 清单有遗漏，本迁移全表幂等 ensure）

Revision ID: 0039_ensure_audit_cols
Revises: 0037_audit_columns

对每张表逐一检查 6 个审计列，缺哪个加哪个；不依赖预置清单，
因此能覆盖 0037 遗漏的表（如 agent_profile_skills.created_at）。
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0039_ensure_audit_cols"
down_revision: Union[str, None] = "0037_audit_columns"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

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

COLUMNS = {
    "created_at": sa.DateTime(timezone=True),
    "updated_at": sa.DateTime(timezone=True),
    "created_by": sa.Integer(),
    "updated_by": sa.Integer(),
    "deleted_at": sa.DateTime(timezone=True),
    "deleted_by": sa.Integer(),
}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for table in TABLES:
        if not inspector.has_table(table):
            continue
        existing = {c["name"] for c in inspector.get_columns(table)}
        missing = [name for name in COLUMNS if name not in existing]
        if not missing:
            continue
        with op.batch_alter_table(table) as batch:
            for name in missing:
                batch.add_column(sa.Column(name, COLUMNS[name], nullable=True))
        # 刷新 inspector（MySQL 非事务 DDL，列已真实存在）
        inspector = sa.inspect(bind)
        existing = {c["name"] for c in inspector.get_columns(table)}
        if "created_at" in existing and "updated_at" in existing:
            bind.execute(sa.text(
                f"UPDATE {table} SET created_at = COALESCE(created_at, updated_at), "
                f"updated_at = COALESCE(updated_at, created_at) "
                f"WHERE created_at IS NULL OR updated_at IS NULL"
            ))


def downgrade() -> None:
    pass
