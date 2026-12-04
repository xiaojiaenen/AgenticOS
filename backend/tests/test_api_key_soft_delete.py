"""API Key 吊销 = 软删除的安全契约（阶段二最高风险点）。

历史事故假想：如果吊销只是物理删行，或软删后鉴权链忘记过滤 deleted_at，
已吊销的 Key 仍能调用 /v1/* 网关 —— 凭证撤销失效。这里锁死：
1. revoke 后行仍在库（deleted_at 非空），但 list 不再出现；
2. authenticate_api_key 对已吊销 Key 返回 None；
3. 已吊销 Key 的 key_hash 已释放（可重建同值，唯一键不残留）。
"""
from __future__ import annotations

from uuid import uuid4

from sqlalchemy import select

from app.core.security import hash_password
from app.db.models import ApiKeyModel, UserModel
from app.db.session import create_db_session
from app.services.api_key_service import (
    authenticate_api_key,
    create_api_key,
    list_api_keys,
    revoke_api_key,
)
from tests.conftest import safe_delete_users


def _make_user() -> str:
    email = f"softdel-apikey-{uuid4().hex[:8]}@example.com"
    with create_db_session() as db:
        u = UserModel(
            email=email, name="软删测试",
            password_hash=hash_password("apikey-test-123"),
            role="user", is_active=True,
        )
        db.add(u)
        db.commit()
        db.refresh(u)
    return email


def _uid_of(email: str) -> int:
    with create_db_session() as db:
        return int(db.query(UserModel).filter(UserModel.email == email).one().id)


def test_revoke_soft_deletes_and_invalidates():
    email = _make_user()
    try:
        uid = _uid_of(email)
        created = create_api_key(uid, "test")
        raw = created["key"]
        kid = created["id"]

        # 吊销前可用
        assert authenticate_api_key(raw) is not None
        assert any(k["id"] == kid for k in list_api_keys(uid))

        assert revoke_api_key(uid, kid) is True

        # 吊销后：鉴权失效 + 列表不可见 + 行仍在（软删）
        assert authenticate_api_key(raw) is None
        assert not any(k["id"] == kid for k in list_api_keys(uid))
        with create_db_session() as db:
            row = db.scalar(select(ApiKeyModel).where(ApiKeyModel.id == kid).execution_options(include_deleted=True))
            assert row is not None, "软删不应物理删行"
            assert row.deleted_at is not None
            assert row.deleted_by == uid
            assert "-revoked-" in row.key_hash  # 唯一键已释放
        assert revoke_api_key(uid, kid) is False, "重复吊销应失败（已删行不可再删）"
    finally:
        safe_delete_users(email)


def test_revoke_releases_unique_hash():
    """软删后 key_hash 不再是原值，同 hash 无唯一冲突。"""
    email = _make_user()
    try:
        uid = _uid_of(email)
        created = create_api_key(uid, "u1")
        kid = created["id"]
        with create_db_session() as db:
            before = db.scalar(select(ApiKeyModel).where(ApiKeyModel.id == kid).execution_options(include_deleted=True)).key_hash
        revoke_api_key(uid, kid)
        with create_db_session() as db:
            after = db.scalar(select(ApiKeyModel).where(ApiKeyModel.id == kid).execution_options(include_deleted=True)).key_hash
        assert after != before
        assert "-revoked-" in after
    finally:
        safe_delete_users(email)
