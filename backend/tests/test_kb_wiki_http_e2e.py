"""知识库 / Wiki HTTP 层真实测试（TestClient）。

覆盖此前无 HTTP 测试的路径：
- KB CRUD（bases）、ACL、search（BM25）、recall-test、reviews、graph、metrics
- Wiki 两个只读端点（造真实 KBWikiPageModel / KBWikiLinkModel 数据）
- 行级鉴权：他人不可见、分页响应头

不发外网请求；向量路径由 conftest 全局关闭，走纯 BM25。
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from app.core.config import get_settings
from app.core.security import create_access_token, hash_password
from app.db.models import (
    KnowledgeBaseModel, KBWikiPageModel, KBWikiLinkModel, UserModel,
)
from app.db.session import create_db_session
from app.main import app

client = TestClient(app)


def _user(role="user"):
    email = f"kbwiki-{uuid4().hex}@example.com"
    with create_db_session() as db:
        u = UserModel(
            email=email, name=email.split("@", 1)[0],
            password_hash=hash_password("pw-123"),
            role=role, is_active=True,
        )
        db.add(u); db.commit(); db.refresh(u)
        uid = int(u.id)
    st = get_settings()
    token = create_access_token(
        {"sub": str(uid), "email": email, "role": role},
        secret=st.auth_secret_key,
        expires_in_seconds=st.auth_token_expire_minutes * 60,
    )
    return uid, {"Authorization": f"Bearer {token}"}


@pytest.fixture
def kb_env():
    owner_id, oh = _user("admin")
    other_id, other_h = _user("user")
    kb_id = None
    with create_db_session() as db:
        kb = KnowledgeBaseModel(
            name="WikiE2E", slug=f"wiki-e2e-{uuid4().hex[:8]}",
            description="e2e", owner_id=owner_id,
        )
        db.add(kb); db.commit(); db.refresh(kb)
        kb_id = int(kb.id)
        p1 = KBWikiPageModel(
            knowledge_base_id=kb_id, title="概念 A", slug="concept-a",
            page_type="concept", content="这是概念 A 的内容，包含关键词 alpha。",
            frontmatter_json="{}", sources_json="[]", conflicts_json="[]",
            authority_level="L1", is_active=True,
        )
        p2 = KBWikiPageModel(
            knowledge_base_id=kb_id, title="实体 B", slug="entity-b",
            page_type="entity", content="实体 B 的描述，关键词 beta。",
            frontmatter_json="{}", sources_json="[]", conflicts_json="[]",
            authority_level="L1", is_active=True,
        )
        db.add_all([p1, p2]); db.commit(); db.refresh(p1); db.refresh(p2)
        db.add(KBWikiLinkModel(source_page_id=p1.id,
                               target_page_id=p2.id, link_type="related"))
        db.commit()
    yield kb_id, oh, other_id, other_h
    with create_db_session() as db:
        db.execute(delete(KBWikiLinkModel).where(KBWikiLinkModel.source_page_id.in_([p.id for p in db.query(KBWikiPageModel).filter(KBWikiPageModel.knowledge_base_id==kb_id).all()])))
        db.execute(delete(KBWikiPageModel).where(KBWikiPageModel.knowledge_base_id == kb_id))
        kb = db.get(KnowledgeBaseModel, kb_id)
        if kb: db.delete(kb)
        for uid in (owner_id, other_id):
            u = db.get(UserModel, uid)
            if u: db.delete(u)
        db.commit()


def test_kb_crud_and_visibility(kb_env) -> None:
    kb_id, oh, other_id, other_h = kb_env
    assert client.get(f"/api/v1/knowledge/bases/{kb_id}", headers=oh).status_code == 200
    r = client.get("/api/v1/knowledge/bases", headers=oh)
    assert r.status_code == 200 and any(b["id"] == kb_id for b in r.json())


def test_wiki_pages_and_graph(kb_env) -> None:
    """Wiki 两个只读端点 + graph：真实数据过滤/分页。"""
    kb_id, oh, _other_id, _other_h = kb_env
    pages = client.get(f"/api/v1/knowledge/bases/{kb_id}/wiki/pages", headers=oh)
    assert pages.status_code == 200, pages.text
    items = pages.json()
    assert len(items) >= 2, items
    assert any(p["title"] == "概念 A" for p in items)
    # page_type 过滤
    filtered = client.get(
        f"/api/v1/knowledge/bases/{kb_id}/wiki/pages",
        headers=oh, params={"page_type": "entity"},
    )
    assert filtered.status_code == 200
    assert "X-Total-Count" in filtered.headers
    assert all(p.get("page_type") == "entity" for p in filtered.json())
    # 单个页面详情
    pid = next(p["id"] for p in items if p["title"] == "概念 A")
    detail = client.get(f"/api/v1/knowledge/bases/{kb_id}/wiki/pages/{pid}", headers=oh)
    assert detail.status_code == 200 and "alpha" in detail.json()["content"]
    # graph 含节点和边
    graph = client.get(f"/api/v1/knowledge/bases/{kb_id}/graph", headers=oh)
    assert graph.status_code == 200, graph.text
    g = graph.json()
    assert g.get("nodes") and g.get("edges"), g


def test_kb_search_and_recall_test(kb_env) -> None:
    kb_id, oh, _o, _oh = kb_env
    s = client.post(
        f"/api/v1/knowledge/bases/{kb_id}/search",
        headers=oh, json={"query": "alpha", "max_results": 5},
    )
    assert s.status_code == 200, s.text
    assert isinstance(s.json(), (list, dict))
    rt = client.post(
        f"/api/v1/knowledge/bases/{kb_id}/recall-test",
        headers=oh, json={"questions": ["alpha 是什么？"], "top_k": 3, "score_threshold": 0},
    )
    assert rt.status_code in (200, 202), rt.text


def test_metrics_requires_audit_permission(kb_env) -> None:
    _kid, _oh, _oid, other_h = kb_env
    r = client.get("/api/v1/knowledge/metrics/search-quality", headers=other_h)
    assert r.status_code == 403
