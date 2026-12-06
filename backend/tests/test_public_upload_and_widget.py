"""公开页附件上传与 widget 契约（Batch 7 二期）。

公开上传是**匿名入口**，三道闸缺一不可：
1. 发布者开启 allow_upload；
2. 访问码正确（若设置了）；
3. session_token 是本服务签发的、绑定本 slug 的会话 token。

少了第 3 条，任何人都能往别人的公开会话里塞文件。
"""
from __future__ import annotations

import io
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.db.models import AgentProfileModel, UserModel
from app.db.session import create_db_session
from app.main import app
from app.services.public_session import issue_session_token


@pytest.fixture()
def client():
    return TestClient(app)


def _mk_published(suffix: str, config: str) -> tuple[int, int]:
    with create_db_session() as db:
        owner = UserModel(
            email=f"up-owner-{suffix}@test.local",
            name="up-owner",
            password_hash="test-only",
        )
        db.add(owner)
        db.flush()
        profile = AgentProfileModel(
            owner_id=owner.id,
            name=f"上传测试-{suffix}",
            slug=f"up-app-{suffix}",
            description="",
            system_prompt="你是上传测试助手",
            response_mode="general",
            enabled=True,
            published=True,
            publish_slug=f"up-slug-{suffix}",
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


def _post_file(client, slug: str, *, token: str, code: str = "", name: str = "a.txt",
               content: bytes = b"hello"):
    return client.post(
        f"/api/v1/public/agents/{slug}/upload",
        files={"file": (name, io.BytesIO(content), "text/plain")},
        data={"session_token": token, "access_code": code},
    )


def test_upload_rejected_when_disabled(client):
    suffix = uuid4().hex[:8]
    profile_id, owner_id = _mk_published(suffix, '{"allow_upload": false}')
    try:
        token = issue_session_token(f"up-slug-{suffix}", f"pub-{suffix}-s1")
        resp = _post_file(client, f"up-slug-{suffix}", token=token)
        assert resp.status_code == 403
        assert "未开启" in resp.json()["detail"]
    finally:
        _cleanup(profile_id, owner_id)


def test_upload_requires_valid_session_token(client):
    suffix = uuid4().hex[:8]
    profile_id, owner_id = _mk_published(suffix, '{"allow_upload": true}')
    try:
        # 无 token
        assert _post_file(client, f"up-slug-{suffix}", token="").status_code == 403
        # 伪造 token
        assert _post_file(client, f"up-slug-{suffix}", token="not-a-token").status_code == 403
        # 别的 slug 的 token（跨应用）
        other = issue_session_token("some-other-slug", "pub-x-s1")
        assert _post_file(client, f"up-slug-{suffix}", token=other).status_code == 403
    finally:
        _cleanup(profile_id, owner_id)


def test_upload_requires_access_code_when_set(client):
    suffix = uuid4().hex[:8]
    profile_id, owner_id = _mk_published(
        suffix, '{"allow_upload": true, "access_code": "secret123"}'
    )
    try:
        token = issue_session_token(f"up-slug-{suffix}", f"pub-{suffix}-s2")
        assert _post_file(client, f"up-slug-{suffix}", token=token).status_code == 403
        ok = _post_file(client, f"up-slug-{suffix}", token=token, code="secret123")
        assert ok.status_code == 200
    finally:
        _cleanup(profile_id, owner_id)


def test_upload_rejects_disallowed_extension(client):
    suffix = uuid4().hex[:8]
    profile_id, owner_id = _mk_published(suffix, '{"allow_upload": true}')
    try:
        token = issue_session_token(f"up-slug-{suffix}", f"pub-{suffix}-s3")
        resp = _post_file(client, f"up-slug-{suffix}", token=token, name="evil.exe")
        assert resp.status_code == 400
        assert "不支持的文件类型" in resp.json()["detail"]
    finally:
        _cleanup(profile_id, owner_id)


def test_upload_rejects_oversize(client):
    suffix = uuid4().hex[:8]
    profile_id, owner_id = _mk_published(suffix, '{"allow_upload": true}')
    try:
        token = issue_session_token(f"up-slug-{suffix}", f"pub-{suffix}-s4")
        big = b"x" * (10 * 1024 * 1024 + 1)
        resp = _post_file(client, f"up-slug-{suffix}", token=token, content=big)
        assert resp.status_code == 413
    finally:
        _cleanup(profile_id, owner_id)


def test_upload_success_returns_rel_path(client):
    suffix = uuid4().hex[:8]
    profile_id, owner_id = _mk_published(suffix, '{"allow_upload": true}')
    try:
        token = issue_session_token(f"up-slug-{suffix}", f"pub-{suffix}-s5")
        resp = _post_file(client, f"up-slug-{suffix}", token=token, name="notes.md",
                          content=b"# hi")
        assert resp.status_code == 200
        body = resp.json()
        assert body["filename"] == "notes.md"
        assert body["size"] == 4
        assert body["rel_path"]
        # 文件名净化：路径成分被剥掉
        assert "/" not in body["filename"]
    finally:
        _cleanup(profile_id, owner_id)


def test_widget_script_has_safety_and_config(client):
    suffix = uuid4().hex[:8]
    profile_id, owner_id = _mk_published(suffix, "{}")
    try:
        resp = client.get(f"/api/v1/public/agents/up-slug-{suffix}/widget.js")
        assert resp.status_code == 200
        js = resp.text
        # 安全：iframe 的 sandbox 属性值里不能含 allow-same-origin
        # （否则可读宿主 localStorage）。注释里提到这个词是说明，不算违规 ——
        # 所以要精确检查 setAttribute('sandbox', ...) 的取值。
        import re

        sandbox_match = re.search(r"setAttribute\('sandbox',\s*'([^']*)'\)", js)
        assert sandbox_match, "未找到 sandbox 属性设置"
        sandbox_value = sandbox_match.group(1)
        assert "allow-same-origin" not in sandbox_value
        assert "allow-scripts" in sandbox_value
        # 配置项齐全
        for attr in ("data-position", "data-theme", "data-brand", "data-open", "data-label"):
            assert attr in js
        # 懒加载：先不设 src，首次打开才赋值
        assert "ensureLoaded" in js
        # 双向 postMessage
        assert "agenticos:close" in js
        assert "agenticos:visibility" in js
        # 键盘可达
        assert "Escape" in js
    finally:
        _cleanup(profile_id, owner_id)


def test_widget_unknown_slug_404(client):
    assert client.get("/api/v1/public/agents/no-such-slug-widget/widget.js").status_code == 404
