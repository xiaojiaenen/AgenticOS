"""Browser handoff (one-time authorization code) for desktop login."""

from uuid import uuid4

from fastapi.testclient import TestClient

from app.main import app
from tests.test_auth import cleanup_test_users

client = TestClient(app)


def test_desktop_browser_login_code_handoff() -> None:
    email = f"desktop-web-{uuid4().hex}@example.com"
    password = "password-123"
    try:
        reg = client.post(
            "/api/v1/auth/register",
            json={"email": email, "name": "Desktop Web", "password": password},
        )
        assert reg.status_code == 201
        web_token = reg.json()["access_token"]
        headers = {"Authorization": f"Bearer {web_token}"}

        # Unauthenticated web sessions cannot mint codes; bad codes cannot exchange.
        assert client.post("/api/v1/desktop/auth/code").status_code in (401, 403)
        bad = client.post(
            "/api/v1/desktop/auth/exchange",
            json={"code": "invalid-code-000000000000"},
        )
        assert bad.status_code == 401

        minted = client.post("/api/v1/desktop/auth/code", headers=headers)
        assert minted.status_code == 200
        code = minted.json()["code"]
        assert len(code) >= 32

        # Exchange yields a working platform JWT for the same user.
        exchanged = client.post("/api/v1/desktop/auth/exchange", json={"code": code})
        assert exchanged.status_code == 200
        body = exchanged.json()
        assert body["user"]["email"] == email
        desktop_token = body["access_token"]
        model = client.get(
            "/api/v1/desktop/model",
            headers={"Authorization": f"Bearer {desktop_token}"},
        )
        assert model.status_code == 200

        # Single-use: replay must fail.
        replay = client.post("/api/v1/desktop/auth/exchange", json={"code": code})
        assert replay.status_code == 401
    finally:
        cleanup_test_users(email)
