"""应用访问控制：access_mode + app_access 白名单

Revision ID: 0035_app_access_control
Revises: 0034_app_users_platform_id

## 背景

应用化平台只允许 AgenticOS 平台账号登录后，还需要回答「**哪些人能进、
哪些人不能进**」：默认所有登录的平台用户可访问；敏感应用可切换为白名单
（仅 app_access 名单里的平台用户）。

- ``apps.access_mode``：``all``（默认）/ ``allowlist``；
- ``app_access``：``(app_id, user_id)`` 唯一，移除立即生效（请求时实时查）。

## 兼容

- 老库：apps 表存在才加列；已有行默认 ``all``（不改变现有访问语义）；
  表/索引已存在幂等跳过。
- 新库：create_all 已按模型建好，本迁移跳过。
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0035_app_access_control"
down_revision: Union[str, None] = "0034_app_users_platform_id"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = inspector.get_table_names()

    if "apps" in tables:
        columns = {c["name"] for c in inspector.get_columns("apps")}
        if "access_mode" not in columns:
            op.add_column(
                "apps",
                sa.Column("access_mode", sa.String(length=16), nullable=True, server_default="all"),
            )
            # 存量行统一补 all（server_default 已覆盖，这里显式兜底）
            op.execute("UPDATE apps SET access_mode = 'all' WHERE access_mode IS NULL")
        indexes = {i["name"] for i in inspector.get_indexes("apps")}
        if "ix_apps_access_mode" not in indexes:
            op.create_index("ix_apps_access_mode", "apps", ["access_mode"])

    if "app_access" not in tables:
        op.create_table(
            "app_access",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("app_id", sa.String(length=64), sa.ForeignKey("apps.id"), nullable=False),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint("app_id", "user_id", name="uq_app_access_app_user"),
        )
        op.create_index("ix_app_access_app_id", "app_access", ["app_id"])
        op.create_index("ix_app_access_user_id", "app_access", ["user_id"])


def downgrade() -> None:
    # 不回收：白名单是访问控制数据，误删会造成越权。
    pass
