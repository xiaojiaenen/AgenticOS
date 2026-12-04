from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.core.config import get_settings
from app.db.models import AuthSessionModel, UserModel
from app.db.session import create_db_session
from app.main import app

client = TestClient(app)


def cleanup_test_users(*emails: str) -> None:
    from sqlalchemy import bindparam, text


    with create_db_session() as db:
        user_ids = db.scalars(select(UserModel.id).where(UserModel.email.in_(emails))).all()
        if user_ids:
            db.execute(delete(AuthSessionModel).where(AuthSessionModel.user_id.in_(user_ids)))
            db.execute(
                text("DELETE FROM user_installed_agents WHERE user_id IN :uids").bindparams(bindparam("uids", expanding=True)),
                {"uids": user_ids},
            )
            db.execute(
                text("DELETE FROM api_keys WHERE user_id IN :uids").bindparams(bindparam("uids", expanding=True)),
                {"uids": user_ids},
            )
        db.execute(delete(UserModel).where(UserModel.email.in_(emails)))
        db.commit()


def test_register_login_and_me() -> None:
    email = f"user-{uuid4().hex}@example.com"
    password = "password-123"

    try:
        register_response = client.post(
            "/api/v1/auth/register",
            json={"email": email, "name": "Test User", "password": password},
        )
        assert register_response.status_code == 201
        register_payload = register_response.json()
        assert register_payload["user"]["email"] == email
        assert register_payload["access_token"]

        duplicate_response = client.post(
            "/api/v1/auth/register",
            json={"email": email, "name": "Test User", "password": password},
        )
        assert duplicate_response.status_code == 400

        login_response = client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": password},
        )
        assert login_response.status_code == 200
        token = login_response.json()["access_token"]

        me_response = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert me_response.status_code == 200
        assert me_response.json()["email"] == email
    finally:
        cleanup_test_users(email)


def test_login_rejects_bad_password() -> None:
    email = f"user-{uuid4().hex}@example.com"
    try:
        client.post(
            "/api/v1/auth/register",
            json={"email": email, "name": "Test User", "password": "password-123"},
        )

        response = client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": "wrong-password"},
        )
        assert response.status_code == 401
    finally:
        cleanup_test_users(email)


def test_logout_revokes_token() -> None:
    email = f"user-{uuid4().hex}@example.com"
    password = "password-123"

    try:
        register_response = client.post(
            "/api/v1/auth/register",
            json={"email": email, "name": "Test User", "password": password},
        )
        token = register_response.json()["access_token"]

        logout_response = client.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {token}"})
        assert logout_response.status_code == 200

        me_response = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert me_response.status_code == 401
    finally:
        cleanup_test_users(email)


def test_login_rate_limit_blocks_after_repeated_failures() -> None:
    email = f"user-{uuid4().hex}@example.com"
    password = "password-123"

    try:
        # 限流是双维度（email + IP，P1-5）：TestClient 的所有请求共用同一个
        # 客户端 IP，前面测试留下的 IP 维度计数会让本轮提前触发 429。
        # 先清空该 IP 与 email 的限流状态，让断言回到"本测试自己制造的失败次数"。
        from app.services import rate_limiter
        from app.core.config import get_settings as _gs

        rate_limiter.clear_rate_limit(_gs(), "login", email=email, client_ip="testclient")
        rate_limiter.clear_rate_limit(_gs(), "register", email=email, client_ip="testclient")

        client.post(
            "/api/v1/auth/register",
            json={"email": email, "name": "Test User", "password": password},
        )
        # 注册成功会清掉 register 维度的计数，但 login 维度可能被前面测试污染
        rate_limiter.clear_rate_limit(_gs(), "login", email=email, client_ip="testclient")

        attempts = get_settings().auth_rate_limit_max_attempts
        for _ in range(attempts):
            response = client.post(
                "/api/v1/auth/login",
                json={"email": email, "password": "wrong-password"},
            )
            assert response.status_code == 401

        blocked_response = client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": password},
        )
        assert blocked_response.status_code == 429
    finally:
        cleanup_test_users(email)
