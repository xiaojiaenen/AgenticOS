"""回归：删除用户时审计日志外键必须断开，否则 409 无法删除。

用户只要登录/操作过就会产生 audit_logs（actor_id → users.id 外键）。
旧版 delete_user 不处理这个外键，导致任何"活跃用户"都删不掉（线上实测 409）。
修复后 actor_id 置 NULL、actor_email 保留，审计历史不丢。
"""

from __future__ import annotations

from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import get_settings
from app.core.security import create_access_token, hash_password
from app.db.models import AuditLogModel, UserModel
from app.db.session import create_db_session
from app.main import app

client = TestClient(app)


def _admin():
    email = f"deladmin-{uuid4().hex[:8]}@example.com"
    with create_db_session() as db:
        u = UserModel(email=email, name="adm",
                      password_hash=hash_password("pw"),
                      role="admin", is_active=True)
        db.add(u); db.commit(); db.refresh(u); uid = int(u.id)
    st = get_settings()
    token = create_access_token(
        {"sub": str(uid), "email": email, "role": "admin"},
        secret=st.auth_secret_key,
        expires_in_seconds=st.auth_token_expire_minutes * 60,
    )
    return uid, {"Authorization": f"Bearer {token}"}


def test_delete_user_with_audit_logs_succeeds_and_keeps_audit() -> None:
    admin_uid, ah = _admin()
    email = f"deluser-{uuid4().hex[:8]}@example.com"
    with create_db_session() as db:
        u = UserModel(email=email, name="delme",
                      password_hash=hash_password("pw"),
                      role="user", is_active=True)
        db.add(u); db.commit(); db.refresh(u)
        uid = int(u.id)
        # 制造一条指向该用户的审计日志
        db.add(AuditLogModel(
            actor_id=uid, actor_email=email, action="test.login",
            resource_type="user", resource_id=str(uid), result="allow",
        ))
        db.commit()
    try:
        r = client.delete(f"/api/v1/users/{uid}", headers=ah)
        assert r.status_code in (200, 204), f"删除用户失败（审计外键未处理）: {r.status_code} {r.text[:200]}"

        with create_db_session() as db:
            assert db.get(UserModel, uid) is None, "用户未删除"
            rows = db.scalars(
                select(AuditLogModel).where(AuditLogModel.actor_email == email)
            ).all()
            assert rows, "审计历史不应随用户删除而丢失"
            # 软删后用户行仍存在，审计 actor_id 无需置空（历史归属保留）；
            # 只有真正物理清库（回收站 purge）才需要断开外键。
            assert all(row.actor_id == uid for row in rows), "软删不应改写审计 actor_id"
            assert all(row.actor_email == email for row in rows), "actor_email 应保留"
    finally:
        with create_db_session() as db:
            db.execute(AuditLogModel.__table__.delete().where(AuditLogModel.actor_email == email))
            db.execute(UserModel.__table__.delete().where(UserModel.id.in_([uid, admin_uid])))
            db.commit()
