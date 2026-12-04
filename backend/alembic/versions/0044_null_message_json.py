"""0044：把存量消息的 `message_json` blob 置 NULL（双写收敛第二步）。

Revision ID: 0044_null_message_json
Revises: 0043_drop_unused_fulltext

背景（§5.2）：`agent_messages` 此前每条消息同时落 11 个结构化列 +
完整 `message_json` blob，存储翻倍。不敢停写的原因是**去重指纹只读
blob** —— 一旦为 NULL，`_loads(None, {})` 让所有指纹退化成同一个值，
去重直接失效。

现在：
1. `load_message_signatures` 已改为从结构化列
   (`role` / `tool_call_id` / `tool_calls_json` / `content_text`) 构造指纹；
2. 写路径已停止写 blob（新行 `message_json=NULL`）；
3. 读路径结构化列优先，只有 `role` 为空的老行才回退 blob。

本迁移把**结构化列已齐全**的行 blob 清空，释放存储。`role` 为空的行
（0031 之前的真老行）保持原样 —— 它们没有结构化数据，blob 是唯一来源，
清掉就永久丢失内容。

**为什么不一并 drop 列**：drop 列不可逆，且需要确认线上已无 `role` 为空
的残留行。留到下一个版本（观察一两个发布周期后）。

**幂等**：重复执行只是再跑一次同样的 UPDATE，无副作用。
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0044_null_message_json"
down_revision: Union[str, None] = "0043_drop_unused_fulltext"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    # 表可能还不存在：本项目的 schema 是「Base.metadata.create_all() 建表 +
    # alembic 只做增量变更」双轨。全新库跑迁移链时 agent_messages 由
    # create_all 创建，迁移阶段可能还没建出来（取决于调用顺序）。
    # 直接 SELECT 会报 "no such table"，让整条迁移链失败。
    inspector = sa.inspect(bind)
    if "agent_messages" not in inspector.get_table_names():
        print("0044: agent_messages 表尚不存在，跳过（create_all 会建表）")
        return
    # 列也可能不存在（极早期库）
    columns = {c["name"] for c in inspector.get_columns("agent_messages")}
    if "message_json" not in columns or "role" not in columns:
        print("0044: message_json / role 列不存在，跳过")
        return
    # 只清「结构化列齐全」的行：role 非空即说明 0031 迁移已回填过。
    # 分批 UPDATE 避免一次性锁住大表（MySQL 尤其敏感）。
    #
    # 分页方式：按主键游标（`id > last_id`）而不是 LIMIT/OFFSET ——
    # 三种方言（SQLite / MySQL / PostgreSQL）都支持，且不受
    # "UPDATE 后行位置变化"影响。OFFSET 在 MySQL 上是 O(n) 全扫。
    batch = 5000
    total = 0
    last_id = 0
    while True:
        rows = bind.execute(
            sa.text(
                "SELECT id FROM agent_messages "
                "WHERE message_json IS NOT NULL AND role IS NOT NULL "
                "AND id > :last ORDER BY id ASC LIMIT :lim"
            ),
            {"lim": batch, "last": last_id},
        ).fetchall()
        if not rows:
            break
        ids = [r[0] for r in rows]
        bind.execute(
            sa.text(
                "UPDATE agent_messages SET message_json = NULL "
                "WHERE id IN :ids"
            ).bindparams(sa.bindparam("ids", expanding=True)),
            {"ids": ids},
        )
        last_id = ids[-1]
        total += len(ids)
        if len(ids) < batch:
            break
    if total:
        print(f"0044: 清空 {total} 行的 message_json（结构化列已齐全）")


def downgrade() -> None:
    """不可逆：blob 内容已丢弃，无法重建。

    保留空实现而不是 raise —— 降级链条上的其他迁移仍可正常回滚，
    只有这一步的数据回不来（结构化列本身完整，读路径不依赖 blob）。
    """
    pass
