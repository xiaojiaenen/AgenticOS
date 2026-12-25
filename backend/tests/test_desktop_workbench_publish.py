"""桌面端工作台 HTML 共享：复用网页端同一发布/审批/作品库链路。

约束：
- 客户端只能提交 HTML 正文与会话 ID，不能指定 slug（服务端按 u<uid>_s<sid>_v<N> 生成）；
- 导入后建的是网页端同一张 WebsiteDeployModel 的 pending 审批单，默认 private；
- 会话 ID 含路径穿越字符时必须 422，不会在 WEBSITES_DIR 外落盘。
"""
from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from app.api.v1.endpoints import website as website_ep
from app.main import app
from app.services import website_deploy_service as svc_mod
from app.services.permission_service import get_permission_service


@pytest.fixture()
def client():
    return TestClient(app)


@pytest.fixture()
def websites_dir(tmp_path, monkeypatch):
    base = tmp_path / "websites"
    monkeypatch.setattr(website_ep, "_WEBSITES_DIR", base)
    monkeypatch.setattr(svc_mod, "_WEBSITES_DIR", base)
    return base


def _register(client: TestClient):
    email = f"wb-{uuid.uuid4().hex[:10]}@example.local"
    resp = client.post(
        "/api/v1/auth/register",
        json={"name": "wb", "email": email, "password": "secret123"},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    user, token = body["user"], body["access_token"]
    get_permission_service().add_policy(
        f"user:{user['id']}", "*", "feature:deploy_website", "write"
    )
    return user, {"Authorization": f"Bearer {token}"}


def test_import_workbench_reuses_website_deploy_flow(client, websites_dir):
    user, auth = _register(client)
    sid = f"desk{uuid.uuid4().hex[:8]}"
    html = "<!doctype html><html><head><title>我的工作台</title></head><body>hello</body></html>"

    resp = client.post(
        "/api/v1/website/workbench/import",
        headers=auth,
        json={
            "session_id": sid,
            "html": html,
            "title": "我的工作台",
            "description": "本地生成的 Excel 处理工作台",
            "visibility": "private",
        },
    )
    assert resp.status_code == 200, resp.text
    deploy = resp.json()
    assert deploy["status"] == "pending"
    assert deploy["visibility"] == "private"
    assert deploy["project_slug"] == f"u{user['id']}_s{sid}_v1"
    assert deploy["stack"] == "workbench"
    assert deploy["short_url"] == f"/s/{deploy['short_code']}/"

    dist = websites_dir / deploy["project_slug"] / "dist" / "index.html"
    assert dist.read_text(encoding="utf-8") == html

    # 与网页端「我的部署请求」同一张表、同一套查询
    mine = client.get("/api/v1/website/deploys", headers=auth)
    assert mine.status_code == 200
    assert any(d["id"] == deploy["id"] for d in mine.json())

    # 再次导入生成新版本，仍走 pending 审批
    resp2 = client.post(
        "/api/v1/website/workbench/import",
        headers=auth,
        json={"session_id": sid, "html": html + "<!-- v2 -->", "title": "我的工作台 v2"},
    )
    assert resp2.status_code == 200, resp2.text
    assert resp2.json()["project_slug"] == f"u{user['id']}_s{sid}_v2"


@pytest.mark.parametrize("bad_sid", ["../escape", "a/b", "a\\b", "s v1"])
def test_import_workbench_rejects_unsafe_session_id(client, websites_dir, bad_sid):
    _, auth = _register(client)
    resp = client.post(
        "/api/v1/website/workbench/import",
        headers=auth,
        json={"session_id": bad_sid, "html": "<html></html>"},
    )
    assert resp.status_code == 422
