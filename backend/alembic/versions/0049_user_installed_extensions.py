"""0049：新增 user_installed_extensions 用户级 Skill/MCP 安装表

桌面客户端按角色从云端目录安装 Skill / MCP，安装结果按用户持久化。
执行权仍由 /api/v1/desktop/authorize 在线门禁统一约束。

Revision ID: 0049_user_installed_extensions
Revises: 0048_workspace_files
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0049_user_installed_extensions"
down_revision: Union[str, None] = "0048_workspace_files"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("user_installed_extensions"):
        op.create_table(
            "user_installed_extensions",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
            sa.Column("kind", sa.String(16), nullable=False),
            sa.Column("item_id", sa.Integer, nullable=False),
            sa.Column("installed_at", sa.DateTime(timezone=True), nullable=True),
            # Base 的 TimestampMixin 列：ORM 会读写，迁移必须与模型保持一致
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint("user_id", "kind", "item_id", name="uq_user_installed_extension"),
        )


def downgrade() -> None:
    op.drop_table("user_installed_extensions")
