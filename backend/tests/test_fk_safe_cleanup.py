"""回归：测试清理必须在**外键真正生效**的库上也能跑通。

背景：``models.py`` 里几乎所有 ``ForeignKey`` 都没写 ``ondelete``，而 SQLite
默认**不启用**外键（见 [[sqlite-foreign-keys-not-enabled]]）—— 于是本地全绿，
CI 的 PG/MySQL 矩阵却长期红在 teardown（实测 80 failed / 55 errors，
``audit_logs_actor_id_fkey`` / ``llm_provider_chat_models_provider_id_fkey`` /
``agent_profile_tools_profile_id_fkey`` / ``kb_chunks_page_id_fkey`` 一路挡）。
真正的产品 bug 也藏在这里：``delete_provider`` 只删了 credential 没删模型目录，
PG 上删提供商直接 500。

本文件在**单条连接上**打开 ``PRAGMA foreign_keys=ON`` 来模拟 PG 的约束行为，
锁住两件事：
1. ``conftest.safe_delete`` / ``safe_delete_users`` 能递归清掉子表；
2. ``spec.delete_provider`` 会把 ``llm_provider_chat_models`` 一并清掉。
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import event, text


@pytest.fixture()
def fk_enforced_db():
    """返回一个外键真正生效的会话工厂。

    默认 SQLite 连接不校验外键；这里在 engine 的 connect 事件上开 pragma，
    用完移除监听，避免污染其他用例。
    """
    from app.db.session import engine

    def _enable(dbapi_conn, _record):  # noqa: ANN001
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    event.listen(engine, "connect", _enable)
    try:
        yield engine
    finally:
        event.remove(engine, "connect", _enable)


def _new_user(email: str):
    from app.core.security import hash_password
    from app.db.models import UserModel
    from app.db.session import create_db_session

    with create_db_session() as db:
        user = UserModel(
            email=email, name="FK", password_hash=hash_password("x"),
            role="user", is_active=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return int(user.id)


def test_safe_delete_users_handles_audit_logs_and_user_roles(fk_enforced_db) -> None:
    """审计日志（可空 actor_id）置 NULL 保留，user_roles（非空）删行。"""
    from app.db.models import AuditLogModel, UserModel, UserRoleModel
    from app.db.session import create_db_session
    from tests.conftest import safe_delete_users

    email = f"fk-audit-{uuid4().hex[:8]}@test.dev"
    uid = _new_user(email)
    with create_db_session() as db:
        db.add(AuditLogModel(actor_id=uid, actor_email=email, action="t", result="allow"))
        db.add(UserRoleModel(user_id=uid, role_slug="auditor"))
        db.commit()

    safe_delete_users(email)

    with create_db_session() as db:
        assert db.get(UserModel, uid) is None, "用户应被删除"
        rows = db.execute(
            AuditLogModel.__table__.select().where(AuditLogModel.actor_email == email)
        ).all()
        assert rows, "审计历史必须保留"
        assert all(r.actor_id is None for r in rows), "actor_id 应置 NULL 断开外键"
        assert db.execute(
            text("SELECT COUNT(*) FROM user_roles WHERE user_id = :i"), {"i": uid}
        ).scalar() == 0, "user_roles 应被清掉"


def test_safe_delete_cascades_grandchildren(fk_enforced_db) -> None:
    """kb: knowledge_bases → kb_wiki_pages → kb_chunks 三级。"""
    from app.db.models import KBChunkModel, KBWikiPageModel, KnowledgeBaseModel
    from app.db.session import create_db_session
    from tests.conftest import safe_delete

    uid = _new_user(f"fk-kb-{uuid4().hex[:8]}@test.dev")
    with create_db_session() as db:
        kb = KnowledgeBaseModel(name="kb", slug=f"kb-{uuid4().hex[:8]}", owner_id=uid,
                                visibility="private")
        db.add(kb)
        db.commit()
        db.refresh(kb)
        kid = int(kb.id)
        page = KBWikiPageModel(
            knowledge_base_id=kid, title="p", slug=f"p-{uuid4().hex[:6]}",
            page_type="source_summary", content="c",
        )
        db.add(page)
        db.commit()
        db.refresh(page)
        db.add(KBChunkModel(page_id=int(page.id), knowledge_base_id=kid,
                            chunk_index=0, content="t"))
        db.commit()

    safe_delete("knowledge_bases", where_column="id", values=[kid])

    with create_db_session() as db:
        assert db.get(KnowledgeBaseModel, kid) is None
        assert db.execute(text("SELECT COUNT(*) FROM kb_wiki_pages WHERE knowledge_base_id = :i"),
                          {"i": kid}).scalar() == 0
        assert db.execute(text("SELECT COUNT(*) FROM kb_chunks WHERE knowledge_base_id = :i"),
                          {"i": kid}).scalar() == 0


def test_safe_delete_users_cascades_into_owned_kb(fk_enforced_db) -> None:
    """删用户时，他名下的 KB（非空 owner_id）必须先清掉自己的子表再删。

    这是最容易漏的一层：``knowledge_bases.owner_id`` 非空 → 删行；
    但 ``kb_wiki_pages`` 引用它、``kb_chunks`` 又引用 pages。只删 KB 行会在
    PG/MySQL 上撞 ``kb_wiki_pages_knowledge_base_id_fkey``。
    """
    from app.db.models import KBChunkModel, KBWikiPageModel, KnowledgeBaseModel, UserModel
    from app.db.session import create_db_session
    from tests.conftest import safe_delete_user_ids

    email = f"fk-owner-{uuid4().hex[:8]}@test.dev"
    uid = _new_user(email)
    with create_db_session() as db:
        kb = KnowledgeBaseModel(name="kb", slug=f"kb-{uuid4().hex[:8]}", owner_id=uid,
                                visibility="private")
        db.add(kb)
        db.commit()
        db.refresh(kb)
        kid = int(kb.id)
        page = KBWikiPageModel(knowledge_base_id=kid, title="p",
                               slug=f"p-{uuid4().hex[:6]}",
                               page_type="source_summary", content="c")
        db.add(page)
        db.commit()
        db.refresh(page)
        db.add(KBChunkModel(page_id=int(page.id), knowledge_base_id=kid,
                            chunk_index=0, content="t"))
        db.commit()

    safe_delete_user_ids(uid)

    with create_db_session() as db:
        assert db.get(UserModel, uid) is None
        assert db.get(KnowledgeBaseModel, kid) is None, "用户名下的 KB 应被清掉"
        assert db.execute(text("SELECT COUNT(*) FROM kb_wiki_pages WHERE knowledge_base_id = :i"),
                          {"i": kid}).scalar() == 0
        assert db.execute(text("SELECT COUNT(*) FROM kb_chunks WHERE knowledge_base_id = :i"),
                          {"i": kid}).scalar() == 0


def test_delete_provider_also_clears_model_catalog(fk_enforced_db) -> None:
    """产品 bug 回归：删提供商必须连带删模型目录，否则 PG/MySQL 上 500。"""
    from app.db.models import LlmModelCatalogModel, LlmProviderModel
    from app.db.session import create_db_session
    from app.services.llm_providers.spec import delete_provider

    uid = _new_user(f"fk-prov-{uuid4().hex[:8]}@test.dev")
    with create_db_session() as db:
        prov = LlmProviderModel(
            name="pv", slug=f"pv-{uuid4().hex[:8]}", provider_type="openai_compatible",
            base_url="http://x", created_by=uid,
        )
        db.add(prov)
        db.commit()
        db.refresh(prov)
        pid = int(prov.id)
        db.add(LlmModelCatalogModel(provider_id=pid, model_key="k", model_name="n"))
        db.commit()
        row = db.get(LlmProviderModel, pid)
        delete_provider(db, row)
        db.commit()

    with create_db_session() as db:
        assert db.get(LlmProviderModel, pid) is None
        assert db.execute(
            text("SELECT COUNT(*) FROM llm_provider_chat_models WHERE provider_id = :i"),
            {"i": pid},
        ).scalar() == 0, "模型目录必须随提供商一起删掉"


def test_model_declares_ondelete_for_user_references() -> None:
    """模型层必须声明删除语义 —— 这是 PG/MySQL 矩阵能过的根因修复。

    历史问题：60 余处 ``ForeignKey`` 全没写 ``ondelete``，数据库不知道删用户时
    子行该跟着删还是该保留，只能拒绝删除。SQLite 不校验外键掩盖了这一点，
    PG/MySQL 上 17 个测试文件的清理逻辑因此全部失败。
    """
    from app.db.models import Base

    users = Base.metadata.tables["users"]
    missing: list[str] = []
    for table in Base.metadata.sorted_tables:
        for fk in table.foreign_keys:
            if fk.column.table is not users:
                continue
            if not fk.ondelete:
                missing.append(f"{table.name}.{fk.parent.name}")
    assert not missing, (
        "以下引用 users.id 的外键没有 ondelete，PG/MySQL 上删用户会被挡住：\n  "
        + "\n  ".join(missing)
    )


def test_ondelete_matches_column_nullability() -> None:
    """可空列才能 SET NULL；非空列写 SET NULL 会在运行时报 NOT NULL。"""
    from app.db.models import Base

    bad: list[str] = []
    for table in Base.metadata.sorted_tables:
        for fk in table.foreign_keys:
            if (fk.ondelete or "").upper() != "SET NULL":
                continue
            if not fk.parent.nullable:
                bad.append(f"{table.name}.{fk.parent.name}")
    assert not bad, f"非空列不能 SET NULL：{bad}"
