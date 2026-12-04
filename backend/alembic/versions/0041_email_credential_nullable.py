"""0041：user_email_credentials.password 改为可空。

Revision ID: 0041_email_credential_nullable
Revises: 0040_integration_visibility

背景（P0-6）：0004 迁移把该列里所有明文残留置 NULL 清除，但 models.py
声明它是 ``Mapped[str]``（NOT NULL）。本地存量库实证该列 ``notnull=1``，
于是任何存了邮件凭据的库在 0004 清 NULL 时会撞 NOT NULL 约束 →
生产环境直接阻断启动。

修法：把列改成 nullable（三方言各自处理），同步改 models.py。
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0041_email_credential_nullable"
down_revision: Union[str, None] = "0040_integration_visibility"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "user_email_credentials"
COLUMN = "password"


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table(TABLE):
        return
    cols = {c["name"] for c in inspector.get_columns(TABLE)}
    if COLUMN not in cols:
        return
    nullable = next(
        (c["nullable"] for c in inspector.get_columns(TABLE) if c["name"] == COLUMN),
        False,
    )
    if nullable:
        return

    dialect = bind.dialect.name
    if dialect == "mysql":
        # MySQL 需要完整列定义；长度取 models.py 的 512
        op.execute(
            f"ALTER TABLE {TABLE} MODIFY COLUMN {COLUMN} VARCHAR(512) NULL "
            "COMMENT '已弃用，使用 password_encrypted'"
        )
    elif dialect == "postgresql":
        op.execute(f"ALTER TABLE {TABLE} ALTER COLUMN {COLUMN} DROP NOT NULL")
    else:
        # SQLite：batch alter 重建表
        with op.batch_alter_table(TABLE) as batch:
            batch.alter_column(COLUMN, existing_type=sa.String(512), nullable=True)


def downgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name
    inspector = sa.inspect(bind)
    if not inspector.has_table(TABLE):
        return
    cols = {c["name"] for c in inspector.get_columns(TABLE)}
    if COLUMN not in cols:
        return
    # 先把 NULL 填成空串再恢复 NOT NULL（否则存量 NULL 行会挡住）
    op.execute(f"UPDATE {TABLE} SET {COLUMN} = '' WHERE {COLUMN} IS NULL")
    if dialect == "mysql":
        op.execute(
            f"ALTER TABLE {TABLE} MODIFY COLUMN {COLUMN} VARCHAR(512) NOT NULL "
            "COMMENT '已弃用，使用 password_encrypted'"
        )
    elif dialect == "postgresql":
        op.execute(f"ALTER TABLE {TABLE} ALTER COLUMN {COLUMN} SET NOT NULL")
    else:
        with op.batch_alter_table(TABLE) as batch:
            batch.alter_column(COLUMN, existing_type=sa.String(512), nullable=False)
