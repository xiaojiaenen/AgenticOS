"""公开智能体分享卡（OpenGraph，7.6）回归。

两个契约：
1. **info 端点**带上 description / og_image，供执行 JS 的爬虫与真人页面用；
2. **/og 端点**返回服务端渲染的极小 HTML，含 og:title / og:description /
   og:image —— 不执行 JS 的爬虫（Twitter/微信/钉钉）只能靠它。

为什么必须两处都有：SPA 里 JS 改 meta，Twitter 抓取器看不到；纯服务端
HTML 又会让真人用户失去交互。nginx 按 UA 分流（map $http_user_agent）。
"""
from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.db.models import AgentProfileModel, UserModel
from app.db.session import create_db_session
from app.main import app


@pytest.fixture()
def client():
    return TestClient(app)


def _mk_published(suffix: str, config: str) -> tuple[int, int]:
    with create_db_session() as db:
        owner = UserModel(
            email=f"og-owner-{suffix}@test.local",
            name="og-owner",
            password_hash="test-only",
        )
        db.add(owner)
        db.flush()
        profile = AgentProfileModel(
            owner_id=owner.id,
            name=f"分享卡应用-{suffix}",
            slug=f"og-app-{suffix}",
            description="",
            system_prompt="你是分享卡测试助手",
            response_mode="general",
            enabled=True,
            published=True,
            publish_slug=f"og-slug-{suffix}",
            publish_config_json=config,
        )
        db.add(profile)
        db.commit()
        return int(profile.id), int(owner.id)


def _cleanup(profile_id: int, owner_id: int) -> None:
    # agent_profile_tools / agent_profile_skills / audiences 等子表外键无
    # ondelete，裸删父表在 PG/MySQL 上 ForeignKeyViolation（SQLite 不校验）。
    from tests.conftest import safe_delete, safe_delete_user_ids

    safe_delete("agent_profiles", where_column="id", values=[profile_id])
    safe_delete_user_ids(owner_id)


def test_info_exposes_og_fields(client):
    suffix = uuid4().hex[:8]
    profile_id, owner_id = _mk_published(
        suffix,
        '{"title": "分享卡应用", "description": "一句话介绍这个应用。",'
        ' "og_image": "https://cdn.example.com/cover.png"}',
    )
    try:
        body = client.get(f"/api/v1/public/agents/og-slug-{suffix}").json()
        assert body["description"] == "一句话介绍这个应用。"
        assert body["og_image"] == "https://cdn.example.com/cover.png"
    finally:
        _cleanup(profile_id, owner_id)


def test_og_html_contains_meta_tags(client):
    suffix = uuid4().hex[:8]
    profile_id, owner_id = _mk_published(
        suffix,
        '{"title": "OG 标题", "description": "OG 描述",'
        ' "og_image": "https://cdn.example.com/og.png"}',
    )
    try:
        resp = client.get(f"/api/v1/public/agents/og-slug-{suffix}/og")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/html")
        html = resp.text
        assert '<meta property="og:title" content="OG 标题" />' in html
        assert '<meta property="og:description" content="OG 描述" />' in html
        assert '<meta property="og:image" content="https://cdn.example.com/og.png" />' in html
        # 分享卡必须带跳转，爬虫看完仍能引导到真人页
        assert "/app/og-slug-" in html
    finally:
        _cleanup(profile_id, owner_id)


def test_og_html_escapes_html_injection(client):
    """标题里的尖括号必须转义 —— 否则分享卡 HTML 被注入。"""
    suffix = uuid4().hex[:8]
    profile_id, owner_id = _mk_published(
        suffix, '{"title": "<script>alert(1)</script>", "description": "x"}'
    )
    try:
        html = client.get(f"/api/v1/public/agents/og-slug-{suffix}/og").text
        assert "<script>alert(1)</script>" not in html
        assert "&lt;script&gt;" in html
    finally:
        _cleanup(profile_id, owner_id)


def test_og_image_relative_url_dropped(client):
    """相对路径的封面不能作为 og:image（爬虫要求绝对 URL）。"""
    suffix = uuid4().hex[:8]
    profile_id, owner_id = _mk_published(
        suffix, '{"title": "相对图", "og_image": "/static/cover.png"}'
    )
    try:
        body = client.get(f"/api/v1/public/agents/og-slug-{suffix}").json()
        assert body["og_image"] is None
    finally:
        _cleanup(profile_id, owner_id)


def test_unknown_slug_og_404(client):
    assert client.get("/api/v1/public/agents/no-such-slug-og-xyz/og").status_code == 404
