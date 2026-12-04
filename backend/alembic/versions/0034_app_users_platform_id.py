"""app_users 关联 AgenticOS 平台账号

Revision ID: 0034_app_users_platform_id
Revises: 0033_message_columns_longtext

## 背景

应用化平台最初只有「应用自有账号」（app_users 邮箱+密码，独立租户）。
用户要求网站登录直接用 **AgenticOS 平台账号**：同一平台用户在同一应用内
只映射一条记录，新增 ``app_users.platform_user_id``（FK users.id，可空）。

- NULL = 应用自有账号（原 builtin 注册行为不变）；
- 非 NULL = 平台账号登录时自动映射/创建，应用内权限仍按 membership +
  owner 归属判定（与平台角色解耦）。

## 兼容

- 老库：表存在才加列；列/索引已存在幂等跳过；downgrade 不回删（避免
  丢失平台账号映射，重登可自动重建，但没必要冒险）。
- 新库：create_all 已按模型建好列与唯一索引，本迁移全部跳过。
- ``(app_id, platform_user_id)`` 唯一索引：MySQL/SQLite 都允许多个 NULL，
  不影响存量 builtin 账号。
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0034_app_users_platform_id"
down_revision: Union[str, None] = "0033_message_columns_longtext"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "app_users" not in inspector.get_table_names():
        return

    columns = {c["name"] for c in inspector.get_columns("app_users")}
    if "platform_user_id" not in columns:
        op.add_column(
            "app_users",
            sa.Column("platform_user_id", sa.Integer(), nullable=True),
        )

    indexes = {i["name"] for i in inspector.get_indexes("app_users")}
    if "ix_app_users_platform_user_id" not in indexes:
        op.create_index(
            "ix_app_users_platform_user_id", "app_users", ["platform_user_id"],
        )
    if "ux_app_users_app_platform" not in indexes:
        op.create_index(
            "ux_app_users_app_platform",
            "app_users",
            ["app_id", "platform_user_id"],
            unique=True,
        )


def downgrade() -> None:
    # 不回删：平台账号映射可随时重建，但误删会让已登录用户丢失归属。
    pass
