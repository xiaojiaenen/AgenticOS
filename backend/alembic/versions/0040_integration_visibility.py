"""集成可见性：public / private

Revision ID: 0040_integration_visibility
Revises: 0039_ensure_audit_cols

public  = 所有用户可见（仍需绑定智能体）；
private = 只有具备后台集成权限（provider:manage / tool:configure）的用户可见。
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0040_integration_visibility"
down_revision: Union[str, None] = "0039_ensure_audit_cols"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("external_systems"):
        return
    cols = {c["name"] for c in inspector.get_columns("external_systems")}
    if "visibility" not in cols:
        with op.batch_alter_table("external_systems") as batch:
            batch.add_column(sa.Column("visibility", sa.String(16), nullable=False,
                                       server_default="public", index=True))
    # 存量全部视为 public（保持原行为）
    bind.execute(sa.text("UPDATE external_systems SET visibility = 'public' WHERE visibility IS NULL OR visibility = ''"))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("external_systems") and any(
        c["name"] == "visibility" for c in inspector.get_columns("external_systems")
    ):
        with op.batch_alter_table("external_systems") as batch:
            batch.drop_column("visibility")
