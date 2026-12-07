"""0048：新增 workspace_files 文件注册表

Revision ID: 0048_workspace_files
Revises: 0047_fk_ondelete_semantics

统一登记会话工作区里的文件（上传 / 工具写盘 / 产物导出），
让产物库按表查询而非扫目录猜扩展名。文件实体仍在 data/workspaces/ 下，
本表只存索引；存量文件不回填（前端保留目录扫描兜底）。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0048_workspace_files"
down_revision: Union[str, None] = "0047_fk_ondelete_semantics"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("workspace_files"):
        op.create_table(
            "workspace_files",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("user_id", sa.Integer, nullable=False, index=True),
            sa.Column("session_id", sa.String(128), nullable=False, index=True),
            sa.Column("rel_path", sa.String(512), nullable=False),
            sa.Column("name", sa.String(256), nullable=False),
            sa.Column("kind", sa.String(16), nullable=False, server_default="file", index=True),
            sa.Column("mime", sa.String(128), nullable=True),
            sa.Column("size", sa.Integer, nullable=True),
            sa.Column("source", sa.String(64), nullable=True),
            sa.Column("artifact_id", sa.String(128), nullable=True, index=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint("session_id", "rel_path", name="uq_workspace_file_session_path"),
        )
        op.create_index("ix_workspace_files_user_session", "workspace_files", ["user_id", "session_id"])


def downgrade() -> None:
    op.drop_table("workspace_files")
