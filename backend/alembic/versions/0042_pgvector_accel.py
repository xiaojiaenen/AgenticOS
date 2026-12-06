"""0042：PG 上启用 pgvector（可选加速）。

Revision ID: 0042_pgvector_accel
Revises: 0041_email_credential_nullable

背景：``kb_chunks.embedding`` 目前是 Text，存 base64(float32)；检索时
把可见 KB 的全部 embedding 拉回 Python 逐行算余弦。``pgvector.py`` 早就
写好了库内 ``<=>`` 排序路径，但**没有任何迁移创建 vector 列**，于是
``pgvector_available()`` 永远返回 False —— "可选加速"成了"永远不可达"。

策略（保守，零迁移负担）：
- 非 PG / 未装 vector 扩展 → 幂等跳过，行为完全不变；
- PG + 扩展可用 → 若 embedding 列当前是 Text：
  - 表为空 → 直接把列改成 vector(dim)；
  - 表非空 → **跳过**（存量 base64 数据无法无损转成数值向量），
    记录注意：需要管理员跑一次 reindex 重建 embedding 后再手工执行转换。
这样既让新部署能自动启用加速，又不破坏存量数据。
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0042_pgvector_accel"
down_revision: Union[str, None] = "0041_email_credential_nullable"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# 与 config.py 的 KNOWLEDGE_EMBEDDING_LOCAL_DIMENSIONS 默认一致（bge-small-zh-v1.5）
DEFAULT_DIM = 512


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    # 扩展可能未安装：尝试创建，失败则跳过（保留应用侧余弦路径）。
    #
    # **必须用 savepoint 隔离**：PG 里一条语句失败会把**整个事务**标记为
    # aborted，之后任何语句（包括 alembic 自己更新 alembic_version）都报
    # `InFailedSqlTransaction: current transaction is aborted`。此前只写
    # `try/except` 吞掉异常 —— 异常是吞了，事务却已经废了，于是升级到这一步
    # 就整体失败（CI 的 PG 矩阵实测卡在 0041→0042）。
    try:
        with bind.begin_nested():
            bind.execute(sa.text("CREATE EXTENSION IF NOT EXISTS vector"))
    except Exception:  # noqa: BLE001 —— 扩展不可用是合法状态
        return

    inspector = sa.inspect(bind)
    if not inspector.has_table("kb_chunks"):
        return
    col = next(
        (c for c in inspector.get_columns("kb_chunks") if c["name"] == "embedding"),
        None,
    )
    if col is None:
        return
    if str(getattr(col["type"], "", "")).lower().startswith("vector"):
        return  # 已经是 vector 列

    # 只有空表才能无损转换；非空表保留 base64 存量，避免数据损坏
    count = bind.execute(sa.text("SELECT COUNT(*) FROM kb_chunks")).scalar() or 0
    if count > 0:
        # 不抛错：让存量库继续用应用侧余弦（零迁移负担）
        return

    op.execute(
        sa.text(
            f"ALTER TABLE kb_chunks ALTER COLUMN embedding TYPE vector({DEFAULT_DIM}) "
            "USING NULL"
        )
    )
    # HNSW 索引：余弦距离
    op.execute(
        sa.text(
            "CREATE INDEX IF NOT EXISTS ix_kb_chunks_embedding_hnsw "
            "ON kb_chunks USING hnsw (embedding vector_cosine_ops)"
        )
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    inspector = sa.inspect(bind)
    if not inspector.has_table("kb_chunks"):
        return
    col = next(
        (c for c in inspector.get_columns("kb_chunks") if c["name"] == "embedding"),
        None,
    )
    if col is None or not str(getattr(col["type"], "", "")).lower().startswith("vector"):
        return
    op.execute(sa.text("DROP INDEX IF EXISTS ix_kb_chunks_embedding_hnsw"))
    op.execute(
        sa.text("ALTER TABLE kb_chunks ALTER COLUMN embedding TYPE Text USING embedding::text")
    )
