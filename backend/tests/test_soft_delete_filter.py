"""全局软删过滤契约：ORM 查询自动过滤 deleted_at，回收站可显式绕过。"""
from __future__ import annotations

from uuid import uuid4

from sqlalchemy import select

from app.core.security import hash_password
from app.db.models import UserModel
from app.db.session import create_db_session
from app.services.soft_delete import soft_delete
from tests.conftest import safe_delete_users


def test_global_filter_and_include_deleted():
    email = f"softdel-filter-{uuid4().hex[:8]}@example.com"
    with create_db_session() as db:
        u = UserModel(
            email=email, name="probe",
            password_hash=hash_password("x"),
            role="user", is_active=True,
        )
        db.add(u)
        db.commit()
        db.refresh(u)
        uid = int(u.id)
        assert db.scalar(select(UserModel).where(UserModel.id == uid)) is not None

        soft_delete(u, db, actor_id=uid)
        db.commit()

    # 新 session（模拟下一次 HTTP 请求）：select 与 get 都看不到软删行
    with create_db_session() as db:
        assert db.scalar(select(UserModel).where(UserModel.id == uid)) is None
        assert db.get(UserModel, uid) is None
        # 回收站：显式绕过
        assert db.scalar(
            select(UserModel).where(UserModel.id == uid).execution_options(include_deleted=True)
        ) is not None
    safe_delete_users(email)
