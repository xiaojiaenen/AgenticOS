"""app_users 删除 password_hash（应用自有账号彻底移除）

Revision ID: 0036_drop_app_users_password
Revises: 0035_app_access_control

应用自有账号（邮箱+密码）已整体停用：app_users 现在只是「AgenticOS 平台
账号 ↔ 应用」的映射（platform_user_id），不再保存任何密码哈希。

- 老库：列存在才删；SQLite 用 batch_alter_table 重建表，MySQL 直接 ALTER。
- 新库：create_all 不再建该列，迁移跳过。
- downgrade 不恢复（密码语义已不存在）。
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0036_drop_app_users_password"
down_revision: Union[str, None] = "0035_app_access_control"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "app_users" not in inspector.get_table_names():
        return
    columns = {c["name"] for c in inspector.get_columns("app_users")}
    if "password_hash" not in columns:
        return
    with op.batch_alter_table("app_users") as batch:
        batch.drop_column("password_hash")


def downgrade() -> None:
    # 不回加：字段只服务于已停用的应用自有账号。
    pass
