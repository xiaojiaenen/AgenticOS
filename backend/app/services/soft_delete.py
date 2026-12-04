"""软删除统一工具（阶段二/三）。

约定：
- ``deleted_at IS NULL`` = 未删除；非 NULL = 已删除（查询层由 Session 全局过滤）；
- 删除动作只写 ``deleted_at`` / ``deleted_by`` / ``updated_by``，不 ``db.delete()``；
- 唯一键冲突：软删行仍占唯一索引，同值无法重建。soft_delete 会自动给
  **字符串唯一列**追加 ``-deleted-<id>`` 后缀释放键；数值/外键列不碰。
  需要特殊处理时传 ``scramble_unique`` 覆盖默认值。
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy import Select, String
from sqlalchemy.orm import Session

from app.core.timezone import app_now


def active_only(stmt: Select, model: type) -> Select:
    """给查询加 ``deleted_at IS NULL`` 过滤（显式场景用；Session 已全局过滤）。"""
    return stmt.where(model.deleted_at.is_(None))


def _unique_string_columns(row: Any) -> list[str]:
    """找出该行的字符串唯一列。

    覆盖三种唯一约束形态（§5.2）：
    1. 列级 `unique=True`
    2. 单列 `UniqueConstraint`
    3. **复合 `UniqueConstraint` / `Index(unique=True)`** —— 只取其中的
       字符串列（改写字符串列最安全；改写整型外键会破坏外键关系）

    为什么必须覆盖复合约束：`user_roles(user_id, role_slug)`、
    `app_users(app_id, email)` 这类表，软删后如果不改写 `role_slug` /
    `email`，再插入同值记录会撞唯一约束 → **被删用户永远无法重新分配
    同一角色**。此前只认单列约束，这两类表都漏掉了。
    """
    table = row.__table__
    names: set[str] = set()

    def _is_rewritable(col) -> bool:
        """只改写「字符串且非外键」的列。

        外键列绝不能改写：`app_users.app_id` 是 String 型外键，改掉它
        等于把记录挪到另一个应用下（数据错位）。同理 `owner_id` 之类
        的整型外键也不该动（类型判断已排除）。
        """
        if not isinstance(col.type, String):
            return False
        return not col.foreign_keys

    for col in table.columns:
        if col.unique and _is_rewritable(col):
            names.add(col.key)
    for constraint in table.constraints:
        cols = getattr(constraint, "columns", None)
        if cols is None:
            continue
        # 单列与复合都处理：复合约束里挑出字符串列改写
        for col in cols:
            if _is_rewritable(col):
                names.add(col.key)
    # Index(unique=True) 不在 table.constraints 里，单独扫
    for index in table.indexes:
        if not index.unique:
            continue
        for col in index.columns:
            if _is_rewritable(col):
                names.add(col.key)
    return [n for n in names if hasattr(row, n)]


def soft_delete(
    row: Any,
    db: Session,
    *,
    actor_id: int | None = None,
    scramble_unique: dict[str, Callable[[], Any]] | None = None,
) -> None:
    """把一行标记为已删除（不 commit，由调用方控制事务）。"""
    now = app_now()
    row.deleted_at = now
    if actor_id is not None:
        row.deleted_by = actor_id
        row.updated_by = actor_id
    row.updated_at = now

    overrides = scramble_unique or {}
    row_id = getattr(row, "id", 0) or 0
    for column in _unique_string_columns(row):
        value = getattr(row, column, None)
        if value is None:
            continue
        if column in overrides:
            factory = overrides[column]
            if factory is not None:
                setattr(row, column, factory())
        else:
            # 截断以适配列长度（如 String(64)），再追加后缀
            suffix = f"-deleted-{row_id}"
            max_len = getattr(row.__table__.columns[column].type, "length", None)
            base = str(value)[: max(1, (max_len or 255) - len(suffix))]
            setattr(row, column, base + suffix)

    # 调用方额外指定的非字符串唯一列（如 user_id 组合键）
    for column, factory in overrides.items():
        if factory is None or column in _unique_string_columns(row):
            continue
        if hasattr(row, column):
            setattr(row, column, factory())
    db.add(row)


def restore(row: Any, db: Session, *, actor_id: int | None = None) -> None:
    """从软删除恢复（回收站用）。注意：唯一列后缀不自动还原，恢复时需人工处理冲突。"""
    row.deleted_at = None
    row.deleted_by = None
    if actor_id is not None:
        row.updated_by = actor_id
    row.updated_at = app_now()
    db.add(row)
