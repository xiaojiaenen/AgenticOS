"""0043：清理无人消费的 MySQL ngram FULLTEXT 索引。

Revision ID: 0043_drop_unused_fulltext
Revises: 0042_pgvector_accel

背景：0003 建了 MySQL ngram FULLTEXT（ft_kb_wiki_pages_content）为
"手写 SQL 三路检索"服务。检索早已换成 LlamaIndex 进程内 bm25s，
该索引没有任何代码使用，却仍在每次 wiki 页写入时维护。

**注意**：PG 侧的 0027 pg_trgm GIN 索引**不在本迁移删除范围** ——
它们被 test_postgres_dualtrack.py 的相似度检索测试覆盖，且 pgvector
路径之外仍可能作为 fallback 使用。审计原建议一并删除，但测试证明
有消费者，故保留。
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0043_drop_unused_fulltext"
down_revision: Union[str, None] = "0042_pgvector_accel"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name
    inspector = sa.inspect(bind)

    # MySQL ngram FULLTEXT（ft_kb_wiki_pages_content）：无消费者，删。
    if dialect == "mysql" and inspector.has_table("kb_wiki_pages"):
        indexes = {i["name"] for i in inspector.get_indexes("kb_wiki_pages")}
        if "ft_kb_wiki_pages_content" in indexes:
            op.execute(sa.text("ALTER TABLE kb_wiki_pages DROP INDEX ft_kb_wiki_pages_content"))

    # PG trgm GIN 保留（有相似度检索消费者）。


def downgrade() -> None:
    # 索引已无消费者，重建没有意义；downgrade 留空（幂等）
    pass
