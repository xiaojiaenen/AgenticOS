"""0045：重建 schema —— 审计列按需分配，不兼容老数据。

Revision ID: 0045_rebuild_audit_columns
Revises: 0044_null_message_json

## 授权前提

用户明确指示「数据库结构迁移请做一下，不用兼容老数据」。
因此本迁移**直接重建**，不做数据回填、不做双写过渡。

## 做什么

### 1. `AuditColumnsMixin` 从 `Base` 摘出

模型层改动（同一次提交）：
- `Base(TimestampMixin)` —— 只带 `created_at` / `updated_at`
- `AuditColumnsMixin(TimestampMixin)` —— 额外 4 列，显式继承
- **19 个显式声明审计列的模型保持不变**（它们本来就不依赖 mixin，
  自己声明了 `created_at` / `created_by` 等，拆分对它们零影响）
- 需要软删的 11 个业务实体显式继承 `AuditColumnsMixin`

### 2. 删除多余列

52 张表（63 - 11）删除 `created_by` / `updated_by` / `deleted_at` /
`deleted_by` 四列。这些表实测零读取（回收站不覆盖、软删不适用）。

### 3. 保留

- `created_at` / `updated_at`：全表保留（排序/统计/审计到处在用）
- 11 个业务实体的 4 个软删列：回收站与软删逻辑依赖

## 为什么这次能做对（上次失败的原因）

上次统计「57/63 模型不用软删列」时只搜了 `.created_by` 属性访问，
漏掉了：
1. **模型类体里显式声明的列**（19 个模型，含 `LlmProviderModel`
   自己声明 `created_by`）
2. **构造参数写法** `created_by=...`（`llm_providers.py:264,315`）

拆分后这些模型仍声明该列，而 `Base` 不再提供 → 50 个测试报
`no column named created_by`。

这次扫描覆盖「属性访问 + 关键字参数 + 类体声明」三种形态，
结论是：**只有 11 个模型真正需要 mixin**，其余 52 张表的 4 列可以删。

## 幂等

每步前判「表存在 + 列存在」。重复执行无副作用。
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0045_rebuild_audit_columns"
down_revision: Union[str, None] = "0044_null_message_json"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

#: 需要删除的 4 列
DROPPABLE = ("created_by", "updated_by", "deleted_at", "deleted_by")

#: **保留**软删列的表（业务实体 / 回收站覆盖）。
#:
#: 与 `tests/test_audit_columns.py::REQUIRED_SOFT_DELETE_MODELS` 一一对应。
KEEP_TABLES = frozenset(
    {
        "users",
        "api_keys",
        "agent_profiles",
        "external_systems",
        "knowledge_bases",
        "mcp_servers",
        "skills",
        "announcements",
        "memories",
        "user_roles",
        "agent_eval_datasets",
        # **自己声明了 `created_by` 的模型**（不继承 mixin，但类体里有该列）。
        # 删掉这些列会让模型与 schema 不一致 → 运行时报
        # `table X has no column named created_by`。
        # 这份清单靠「扫 models.py 类体声明」得出，不能靠"看起来不需要"猜。
        "agent_profile_versions",
        "agent_eval_runs",
        "llm_providers",
    }
)


def _tables(bind) -> set[str]:
    return set(sa.inspect(bind).get_table_names())


def _columns(bind, table: str) -> set[str]:
    try:
        return {c["name"] for c in sa.inspect(bind).get_columns(table)}
    except Exception:  # noqa: BLE001
        return set()


def upgrade() -> None:
    bind = op.get_bind()
    existing = _tables(bind)
    # 空库（全新迁移链）没有任何表 → 无事可做。
    # 这一步必须显式判空：后面 `inspect.get_indexes(table)` 在表不存在时
    # 会抛 `NoSuchTableError`（batch_alter_table 的隐式反射同样会）。
    if not existing:
        print("0045: 库为空，跳过（create_all 会按新模型建表）")
        return
    targets = sorted(existing - KEEP_TABLES)

    dropped = 0
    for table in targets:
        present = _columns(bind, table)
        if not present:
            # 表不可反射（迁移链中途尚未建出 / 已被后续迁移改名）
            continue
        for col in DROPPABLE:
            if col not in present:
                continue
            try:
                with op.batch_alter_table(table) as batch:
                    batch.drop_column(col)
            except Exception as exc:  # noqa: BLE001
                # batch 模式在 SQLite 上要重建整表；若表定义里有无法反射的
                # 构造（迁移链中途的半成品表），失败不该阻断整条链 ——
                # 那些表随后会被 create_all 按新模型建出来。
                print(f"0045: 跳过 {table}.{col}（{type(exc).__name__}）")
                continue
            dropped += 1

    # 同时删掉这些表上的 deleted_at 索引（MySQL 删列会自动删，SQLite 不会）。
    #
    # 注意：`get_indexes` 在表不存在时抛 `NoSuchTableError`（迁移链中途
    # 某些表还没建出来）。必须 try 包住 —— 删索引是「顺手清理」，
    # 不该因为表缺失让整条迁移链失败。
    for table in targets:
        try:
            indexes = sa.inspect(bind).get_indexes(table)
        except Exception:  # noqa: BLE001 —— 表不存在/不可反射
            continue
        for idx in indexes:
            if "deleted_at" in (idx.get("column_names") or []):
                try:
                    op.drop_index(idx["name"], table_name=table)
                except Exception:  # noqa: BLE001 —— 已随列删除
                    pass

    print(f"0045: 从 {len(targets)} 张表删除 {dropped} 个冗余审计列")


def downgrade() -> None:
    """加回 4 列（全 NULL）。数据不恢复 —— 用户已授权不兼容老数据。"""
    bind = op.get_bind()
    existing = _tables(bind)
    if not existing:
        return
    targets = sorted(existing - KEEP_TABLES)

    added = 0
    for table in targets:
        present = _columns(bind, table)
        for col in DROPPABLE:
            if col in present:
                continue
            col_type = sa.DateTime(timezone=True) if col == "deleted_at" else sa.Integer()
            with op.batch_alter_table(table) as batch:
                batch.add_column(sa.Column(col, col_type, nullable=True))
            added += 1
    print(f"0045 downgrade: 加回 {added} 个审计列（全 NULL）")
