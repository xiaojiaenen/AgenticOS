from uuid import uuid4

from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.security import create_access_token, hash_password
from app.core.timezone import APP_TIMEZONE_NAME
from app.db.models import UserModel
from app.db.session import create_db_session
from app.main import app

client = TestClient(app)


def cleanup_test_users(*emails: str) -> None:
    # 统一走 conftest 的 safe_delete_users：它会按 ORM 元数据清掉所有引用
    # users.id 的子表/列。裸 DELETE 在 SQLite 上永远成功（不校验外键），
    # 到 PG/MySQL 会以 ForeignKeyViolation 打断 teardown。
    from tests.conftest import safe_delete_users

    safe_delete_users(*emails)


def create_admin_token(email: str) -> str:
    with create_db_session() as db:
        admin = UserModel(
            email=email,
            name="Admin User",
            password_hash=hash_password("password-123"),
            role="admin",
            is_active=True,
        )
        db.add(admin)
        db.commit()
        db.refresh(admin)

    settings = get_settings()
    return create_access_token(
        {"sub": str(admin.id), "email": admin.email, "role": admin.role},
        secret=settings.auth_secret_key,
        expires_in_seconds=settings.auth_token_expire_minutes * 60,
    )


def test_admin_user_crud() -> None:
    admin_email = f"admin-{uuid4().hex}@example.com"
    user_email = f"managed-{uuid4().hex}@example.com"
    updated_email = f"managed-updated-{uuid4().hex}@example.com"

    try:
        token = create_admin_token(admin_email)
        headers = {"Authorization": f"Bearer {token}"}

        create_response = client.post(
            "/api/v1/users",
            headers=headers,
            json={
                "email": user_email,
                "name": "Managed User",
                "password": "password-123",
                "role": "user",
                "is_active": True,
            },
        )
        assert create_response.status_code == 201
        create_payload = create_response.json()
        assert create_payload["created_at"].endswith("+08:00")
        user_id = create_payload["id"]

        list_response = client.get("/api/v1/users", headers=headers, params={"search": "Managed"})
        assert list_response.status_code == 200
        listed_item = next(item for item in list_response.json()["items"] if item["id"] == user_id)
        assert listed_item["created_at"].endswith("+08:00")

        update_response = client.patch(
            f"/api/v1/users/{user_id}",
            headers=headers,
            json={"email": updated_email, "name": "Updated User", "role": "admin", "is_active": False},
        )
        assert update_response.status_code == 200
        update_payload = update_response.json()
        assert update_payload["email"] == updated_email
        assert update_payload["role"] == "admin"
        assert update_payload["is_active"] is False

        status_response = client.patch(
            f"/api/v1/users/{user_id}/status",
            headers=headers,
            json={"is_active": True},
        )
        assert status_response.status_code == 200
        assert status_response.json()["is_active"] is True

        with create_db_session() as db:
            persisted = db.get(UserModel, user_id)
            assert persisted is not None
            assert getattr(persisted.created_at.tzinfo, "key", None) == APP_TIMEZONE_NAME

        delete_response = client.delete(f"/api/v1/users/{user_id}", headers=headers)
        assert delete_response.status_code == 204

        get_response = client.get(f"/api/v1/users/{user_id}", headers=headers)
        assert get_response.status_code == 404
    finally:
        cleanup_test_users(admin_email, user_email, updated_email)
