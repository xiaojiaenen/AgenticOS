"""Wiki 页面溯源来源的读写（关联表 ``kb_page_sources``）。

## 为什么不再用 JSON 列

旧实现把来源存成 ``kb_wiki_pages.sources_json``：``["kb_document:3"]``。
没有外键、无法 join、改一个来源要全量重写、也查不了「哪些页面引用了
文档 3」。改成 ``kb_page_sources(page_id, source_type, source_id)`` 后
两者都能做到。

## 对外契约不变

API 与工具层仍然收发字符串引用 ``"kb_document:3"`` —— 只是存储形态变了。
``load_sources()`` / ``replace_sources()`` 负责在两种形态之间转换，
调用方无需感知表结构。
"""
from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.db.models import KBPageSourceModel

DEFAULT_SOURCE_TYPE = "kb_document"


def parse_ref(ref: str) -> tuple[str, int] | None:
    """``"kb_document:3"`` → ``("kb_document", 3)``；非法返回 None。"""
    if not isinstance(ref, str) or ":" not in ref:
        return None
    source_type, _, id_part = ref.partition(":")
    try:
        return source_type, int(id_part)
    except (ValueError, TypeError):
        return None


def load_sources(db: Session, page_id: int) -> list[str]:
    """读取页面的来源列表（保持写入顺序）。"""
    rows = db.scalars(
        select(KBPageSourceModel)
        .where(KBPageSourceModel.page_id == page_id)
        .order_by(KBPageSourceModel.id)
    ).all()
    return [row.as_ref() for row in rows]


def load_sources_bulk(db: Session, page_ids: list[int]) -> dict[int, list[str]]:
    """批量读取多个页面的来源（避免列表渲染时的 N+1）。"""
    if not page_ids:
        return {}
    rows = db.scalars(
        select(KBPageSourceModel)
        .where(KBPageSourceModel.page_id.in_(page_ids))
        .order_by(KBPageSourceModel.id)
    ).all()
    result: dict[int, list[str]] = {}
    for row in rows:
        result.setdefault(row.page_id, []).append(row.as_ref())
    return result


def replace_sources(db: Session, page_id: int, refs: list[str]) -> None:
    """整体替换页面的来源（去重、忽略非法引用）。"""
    db.execute(delete(KBPageSourceModel).where(KBPageSourceModel.page_id == page_id))
    seen: set[tuple[str, int]] = set()
    for ref in refs or []:
        parsed = parse_ref(ref)
        if parsed is None or parsed in seen:
            continue
        seen.add(parsed)
        db.add(
            KBPageSourceModel(
                page_id=page_id, source_type=parsed[0], source_id=parsed[1]
            )
        )
    db.flush()


def append_sources(db: Session, page_id: int, refs: list[str]) -> list[str]:
    """追加来源（已存在的不重复加），返回追加后的完整列表。"""
    existing = load_sources(db, page_id)
    existing_keys = {parse_ref(r) for r in existing}
    for ref in refs or []:
        parsed = parse_ref(ref)
        if parsed is None or parsed in existing_keys:
            continue
        existing_keys.add(parsed)
        db.add(
            KBPageSourceModel(
                page_id=page_id, source_type=parsed[0], source_id=parsed[1]
            )
        )
    db.flush()
    return load_sources(db, page_id)


def pages_referencing(db: Session, source_type: str, source_id: int) -> list[int]:
    """反查：哪些 Wiki 页面引用了某个来源。

    这是关联表带来的新能力 —— JSON 列时代只能全表扫、逐行 json.loads。
    """
    return list(
        db.scalars(
            select(KBPageSourceModel.page_id).where(
                KBPageSourceModel.source_type == source_type,
                KBPageSourceModel.source_id == source_id,
            )
        ).all()
    )
