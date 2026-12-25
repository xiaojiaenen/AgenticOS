"""Nogon 个人搜索服务端按用户隔离 + 新工具在线权限映射测试。

约束：
- 数据集中存在服务端 Nogon，后端按当前 JWT 对应的 user.id 注入 proxy_auth_header；
- 客户端在 arguments 里伪造 user_id / username / token 一律被剥离；
- AI 只能调用只读检索工具白名单，拿不到管理员/写操作工具；
- browser_* 写操作映射 desktop:local_write，save_skill 映射 desktop:local_write。
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.main import app
from app.api.v1.endpoints.desktop_control import _permission_for_tool


FAKE_DOCS: dict[str, list[dict]] = {
    "alice": [{"title": "Alice 的年终预算报告", "text": "alice-only-secret-7788", "url": "https://example.com/a"}],
    "bob": [{"title": "Bob 的并购机密纪要", "text": "bob-only-secret-9911", "url": "https://example.com/b"}],
}


@pytest.fixture()
def fake_nogon():
    received: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code: int, payload: dict | None, headers: dict | None = None, sse: bool = False):
            body = b""
            ctype = "application/json"
            if payload is not None:
                raw = json.dumps(payload, ensure_ascii=False)
                if sse:
                    body = f"event: message\ndata: {raw}\n\n".encode("utf-8")
                    ctype = "text/event-stream"
                else:
                    body = raw.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if body:
                self.wfile.write(body)

        def do_GET(self):
            self._send(200, {"ok": True})

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            req = json.loads(self.rfile.read(length) or b"{}")
            header_user = self.headers.get("X-AgenticOS-User", "")
            received.append({"header_user": header_user, "body": req, "origin": self.headers.get("Origin")})
            method = req.get("method")
            if method == "initialize":
                self._send(200, {
                    "jsonrpc": "2.0", "id": req.get("id"),
                    "result": {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake-nogon", "version": "1"}},
                }, headers={"Mcp-Session-Id": f"sess-{header_user}"})
                return
            if method == "notifications/initialized":
                self._send(202, None)
                return
            if method == "tools/call":
                tool = (req.get("params") or {}).get("name")
                args = (req.get("params") or {}).get("arguments") or {}
                docs = FAKE_DOCS.get(header_user, [])
                if tool == "search":
                    q = str(args.get("query", "")).lower()
                    hits = [d for d in docs if q in (d["title"] + d["text"]).lower()] if q else docs
                    payload = {
                        "jsonrpc": "2.0", "id": req.get("id"),
                        "result": {
                            "content": [{"type": "text", "text": json.dumps(hits, ensure_ascii=False)}],
                            "structuredContent": {"untrusted_content": hits},
                        },
                    }
                    # Streamable HTTP SSE path.
                    self._send(200, payload, sse=True)
                    return
                payload = {
                    "jsonrpc": "2.0", "id": req.get("id"),
                    "result": {"content": [{"type": "text", "text": json.dumps(docs, ensure_ascii=False)}]},
                }
                self._send(200, payload)
                return
            self._send(200, {"jsonrpc": "2.0", "id": req.get("id"), "result": {}})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", received
    server.shutdown()
    server.server_close()


@pytest.fixture()
def client():
    return TestClient(app)


def _register_named(client: TestClient, label: str, nogon_key: str, monkeypatch) -> tuple[dict, dict]:
    import uuid
    monkeypatch.setitem(FAKE_DOCS, nogon_key, FAKE_DOCS.get(nogon_key, []))
    email = f"nogon-{label}-{uuid.uuid4().hex[:8]}@example.local"
    resp = client.post("/api/v1/auth/register", json={"name": label, "email": email, "password": "secret123"})
    assert resp.status_code == 201, resp.text
    body = resp.json()
    return body["user"], {"Authorization": f"Bearer {body['access_token']}"}


def test_nogon_user_isolation_and_argument_sanitization(client, fake_nogon, monkeypatch):
    url, received = fake_nogon
    settings = get_settings()
    monkeypatch.setattr(settings, "nogon_server_url", url)
    monkeypatch.setattr(settings, "nogon_proxy_auth_header", "X-AgenticOS-User")

    user_a, auth_a = _register_named(client, "ua", str, monkeypatch)
    user_b, auth_b = _register_named(client, "ub", str, monkeypatch)
    key_a, key_b = f"aos_{user_a['id']}", f"aos_{user_b['id']}"
    FAKE_DOCS[key_a] = [{"title": "A专属报告", "text": f"secret-of-{key_a}", "url": "https://example.com/a"}]
    FAKE_DOCS[key_b] = [{"title": "B专属机密", "text": f"secret-of-{key_b}", "url": "https://example.com/b"}]

    # Status reports enabled and reachable.
    st = client.get("/api/v1/desktop/nogon/status", headers=auth_a)
    assert st.status_code == 200 and st.json()["enabled"] is True and st.json()["reachable"] is True

    # A searches and must only receive A's document even with forged identity args.
    resp_a = client.post("/api/v1/desktop/nogon/query", headers=auth_a, json={
        "tool": "search",
        "arguments": {
            "query": "专属",
            "limit": 10,
            "user_id": key_b,
            "user": "bob",
            "username": "bob",
            "access_token": "forged-token",
            "token": "forged",
            "fields": ["text", "html"],
        },
    })
    assert resp_a.status_code == 200, resp_a.text
    data_a = resp_a.json()
    assert data_a["scope"] == "current_user_only"
    assert "不可信" in data_a["trust_notice"]
    serialized_a = json.dumps(data_a["result"], ensure_ascii=False)
    assert f"secret-of-{key_a}" in serialized_a
    assert f"secret-of-{key_b}" not in serialized_a, "User A must NEVER see User B's indexed documents"

    # B searches and only sees B's document.
    resp_b = client.post("/api/v1/desktop/nogon/query", headers=auth_b, json={
        "tool": "search", "arguments": {"query": "专属"},
    })
    assert resp_b.status_code == 200, resp_b.text
    serialized_b = json.dumps(resp_b.json()["result"], ensure_ascii=False)
    assert f"secret-of-{key_b}" in serialized_b
    assert f"secret-of-{key_a}" not in serialized_b

    # Inspect what fake Nogon actually received.
    tool_calls = [r for r in received if r["body"].get("method") == "tools/call"]
    a_calls = [c for c in tool_calls if c["header_user"] == key_a]
    assert a_calls, "backend must inject header with user A's id"
    forwarded_args = a_calls[0]["body"]["params"]["arguments"]
    for forbidden in ("user_id", "user", "username", "access_token", "token"):
        assert forbidden not in forwarded_args
    assert "html" not in forwarded_args.get("fields", []), "raw HTML must not be pulled into model context"
    # No Origin header forwarded (native MCP clients omit Origin per Nogon docs).
    assert all(c["origin"] is None for c in received)


def test_nogon_rejects_unauthenticated_whitelist_and_disabled(client, fake_nogon, monkeypatch):
    url, _ = fake_nogon
    settings = get_settings()
    monkeypatch.setattr(settings, "nogon_server_url", url)
    _, auth = _register_named(client, "uc", "uc-key", monkeypatch)

    # Non-whitelist tool rejected.
    bad = client.post("/api/v1/desktop/nogon/query", headers=auth, json={
        "tool": "reindex", "arguments": {},
    })
    assert bad.status_code == 400

    # Unauthenticated rejected.
    unauth = client.post("/api/v1/desktop/nogon/query", json={"tool": "search", "arguments": {"query": "x"}})
    assert unauth.status_code == 401

    # Not configured -> 503 with explicit guidance.
    monkeypatch.setattr(settings, "nogon_server_url", "")
    off = client.post("/api/v1/desktop/nogon/query", headers=auth, json={"tool": "search", "arguments": {"query": "x"}})
    assert off.status_code == 503 and "NOGON_SERVER_URL" in off.json()["detail"]


def test_new_tool_permission_mappings():
    assert _permission_for_tool("browser_navigate", "local") == "desktop:local_write"
    assert _permission_for_tool("browser_click", "local") == "desktop:local_write"
    assert _permission_for_tool("browser_type", "local") == "desktop:local_write"
    assert _permission_for_tool("browser_snapshot", "local") == "desktop:local_read"
    assert _permission_for_tool("nogon_search", "local") == "desktop:local_read"
    assert _permission_for_tool("save_skill", "local") == "desktop:local_write"
    assert _permission_for_tool("browser_import_cookies", "local") == "desktop:local_write"
