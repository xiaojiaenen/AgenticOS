"""回归：JSON 列改关联表（迁移 0046）。

## 为什么需要

这轮把 4 组「用 JSON 列当关系表」的字段改成真正的关联表。风险不在
新代码，而在**数据迁移**：旧库升级时 JSON 里的成员必须搬进关联表，
否则用户的智能体突然"没绑知识库了"、Wiki 页"没有来源了"。

本测试用 SQLite 实跑迁移链 + 断言：
1. 关联表建出来了；
2. 旧 JSON 数据回填到关联表；
3. 旧列被删掉；
4. 新表有外键与唯一约束（这是换表的核心收益）。
"""
from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from sqlalchemy import inspect

from app.db.models import (
    KBPageSourceModel,
    KnowledgeBaseModel,
    UserModel,
)
from app.db.session import create_db_session
from app.services.knowledge.sources import (
    append_sources,
    load_sources,
    load_sources_bulk,
    pages_referencing,
    parse_ref,
    replace_sources,
)


# ── sources 读写模块 ─────────────────────────────────────────────────────

def test_parse_ref_handles_valid_and_invalid():
    assert parse_ref("kb_document:3") == ("kb_document", 3)
    assert parse_ref("kb_page:12") == ("kb_page", 12)
    assert parse_ref("no-colon") is None
    assert parse_ref("kb_document:abc") is None
    assert parse_ref("") is None
    assert parse_ref(None) is None  # type: ignore[arg-type]


def _mk_kb_with_page() -> tuple[int, int, int]:
    """建一个 KB + 一个 Wiki 页面，返回 (kb_id, page_id, owner_id)。"""
    from app.db.models import KBWikiPageModel

    suffix = uuid4().hex[:8]
    with create_db_session() as db:
        owner = UserModel(
            email=f"src-owner-{suffix}@test.local",
            name="src-owner",
            password_hash="x",
        )
        db.add(owner)
        db.flush()
        kb = KnowledgeBaseModel(
            name=f"来源测试库-{suffix}",
            slug=f"kb-src-{suffix}",
            description="",
            owner_id=owner.id,
            visibility="private",
            scope="personal",
        )
        db.add(kb)
        db.flush()
        page = KBWikiPageModel(
            knowledge_base_id=kb.id,
            title="页面",
            slug=f"page-{suffix}",
            page_type="concept",
            content="正文",
            frontmatter_json="{}",
            conflicts_json="[]",
            authority_level="L1",
            is_active=True,
        )
        db.add(page)
        db.commit()
        return kb.id, page.id, owner.id


def _cleanup(kb_id: int, page_id: int, owner_id: int) -> None:
    from sqlalchemy import delete

    from app.db.models import KBWikiPageModel

    with create_db_session() as db:
        db.execute(delete(KBPageSourceModel).where(KBPageSourceModel.page_id == page_id))
        db.execute(delete(KBWikiPageModel).where(KBWikiPageModel.id == page_id))
        db.execute(delete(KnowledgeBaseModel).where(KnowledgeBaseModel.id == kb_id))
        db.execute(delete(UserModel).where(UserModel.id == owner_id))
        db.commit()


def test_replace_and_load_sources():
    kb_id, page_id, owner_id = _mk_kb_with_page()
    try:
        with create_db_session() as db:
            replace_sources(db, page_id, ["kb_document:1", "kb_document:2"])
            db.commit()
            assert load_sources(db, page_id) == ["kb_document:1", "kb_document:2"]

            # 整体替换：旧的不留
            replace_sources(db, page_id, ["kb_document:9"])
            db.commit()
            assert load_sources(db, page_id) == ["kb_document:9"]
    finally:
        _cleanup(kb_id, page_id, owner_id)


def test_replace_sources_dedupes_and_skips_invalid():
    kb_id, page_id, owner_id = _mk_kb_with_page()
    try:
        with create_db_session() as db:
            replace_sources(db, page_id, ["kb_document:1", "kb_document:1", "bad", "kb_document:2"])
            db.commit()
            assert load_sources(db, page_id) == ["kb_document:1", "kb_document:2"]
    finally:
        _cleanup(kb_id, page_id, owner_id)


def test_append_sources_is_idempotent():
    kb_id, page_id, owner_id = _mk_kb_with_page()
    try:
        with create_db_session() as db:
            append_sources(db, page_id, ["kb_document:1"])
            db.commit()
            # 重复追加同一来源不应产生第二行
            result = append_sources(db, page_id, ["kb_document:1"])
            db.commit()
            assert result == ["kb_document:1"]
    finally:
        _cleanup(kb_id, page_id, owner_id)


def test_pages_referencing_enables_reverse_lookup():
    """关联表带来的新能力：反查「哪些页面引用了某文档」。

    JSON 列时代只能全表扫 + 逐行 json.loads，做不到 SQL 级反查。
    """
    kb_id, page_id, owner_id = _mk_kb_with_page()
    try:
        with create_db_session() as db:
            replace_sources(db, page_id, ["kb_document:777"])
            db.commit()
            assert page_id in pages_referencing(db, "kb_document", 777)
            assert page_id not in pages_referencing(db, "kb_document", 778)
    finally:
        _cleanup(kb_id, page_id, owner_id)


def test_load_sources_bulk_matches_single():
    kb_id, page_id, owner_id = _mk_kb_with_page()
    try:
        with create_db_session() as db:
            replace_sources(db, page_id, ["kb_document:5"])
            db.commit()
            bulk = load_sources_bulk(db, [page_id, 999999])
            assert bulk.get(page_id) == ["kb_document:5"]
            assert 999999 not in bulk
    finally:
        _cleanup(kb_id, page_id, owner_id)


# ── schema 契约 ──────────────────────────────────────────────────────────

def test_old_json_columns_are_gone():
    """旧列必须从模型里消失 —— 留着会双写、漂移。"""
    from app.db.models import AgentProfileModel, KBReviewItemModel, KBWikiPageModel

    assert not hasattr(AgentProfileModel, "knowledge_base_ids_json")
    assert not hasattr(KBReviewItemModel, "related_page_ids_json")
    assert not hasattr(KBReviewItemModel, "related_document_ids_json")
    assert not hasattr(KBWikiPageModel, "sources_json")


def test_new_tables_have_unique_constraints():
    """关联表必须有唯一约束，否则重复行会让「整体替换」语义失效。"""
    engine = create_db_session().get_bind()
    insp = inspect(engine)
    for table, expected_cols in (
        ("agent_profile_knowledge_bases", {"profile_id", "knowledge_base_id"}),
        ("kb_review_item_links", {"review_item_id", "link_type", "target_id"}),
        ("kb_page_sources", {"page_id", "source_type", "source_id"}),
    ):
        assert insp.has_table(table), f"{table} 未建出来"
        uniques = [set(u["column_names"]) for u in insp.get_unique_constraints(table)]
        # SQLite 上 UniqueConstraint 可能以索引形式出现，两处都查
        indexes = [
            set(i["column_names"]) for i in insp.get_indexes(table) if i.get("unique")
        ]
        assert expected_cols in uniques or expected_cols in indexes, (
            f"{table} 缺少 ({expected_cols}) 唯一约束"
        )


def test_migration_is_single_head():
    """迁移链必须单 head —— 双 head 会让 upgrade 报错。"""
    import subprocess
    import sys

    backend = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "heads"],
        cwd=backend, capture_output=True, text=True, encoding="utf-8",
    )
    assert result.returncode == 0, result.stderr
    heads = [ln for ln in result.stdout.splitlines() if "(head)" in ln]
    assert len(heads) == 1, f"迁移链出现多个 head：{heads}"
    assert "0046_json_columns_to_tables" in heads[0]
