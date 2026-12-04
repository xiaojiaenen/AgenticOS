"""回归：评测数据集/用例的归属隔离。

历史漏洞：``/agent/evals/datasets`` 四个写端点只依赖 get_current_user，
``_load_dataset`` 只查存在性 —— 任意登录用户可删除/篡改他人数据集与用例。
现在普通用户只能操作自己创建的，管理员（is_admin_like）可代管。
"""

from __future__ import annotations

from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import delete

from app.core.config import get_settings
from app.core.security import create_access_token, hash_password
from app.db.models import EvalCaseModel, EvalDatasetModel, UserModel
from app.db.session import create_db_session
from app.main import app

client = TestClient(app)


def _create_user(role: str = "user") -> tuple[int, str]:
    email = f"eval-own-{uuid4().hex}@example.com"
    with create_db_session() as db:
        user = UserModel(
            email=email,
            name=email.split("@", 1)[0],
            password_hash=hash_password("pw-123"),
            role=role,
            is_active=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return int(user.id), email


def _auth(user_id: int, email: str, role: str) -> dict[str, str]:
    settings = get_settings()
    token = create_access_token(
        {"sub": str(user_id), "email": email, "role": role},
        secret=settings.auth_secret_key,
        expires_in_seconds=settings.auth_token_expire_minutes * 60,
    )
    return {"Authorization": f"Bearer {token}"}


def _cleanup(user_ids: list[int]) -> None:
    with create_db_session() as db:
        db.execute(delete(EvalCaseModel))
        db.execute(delete(EvalDatasetModel))
        for uid in user_ids:
            row = db.get(UserModel, uid)
            if row is not None:
                db.delete(row)
        db.commit()


def test_eval_dataset_and_case_are_owner_isolated() -> None:
    owner_id, owner_email = _create_user()
    other_id, other_email = _create_user()
    admin_id, admin_email = _create_user(role="admin")
    owner_h = _auth(owner_id, owner_email, "user")
    other_h = _auth(other_id, other_email, "user")
    admin_h = _auth(admin_id, admin_email, "admin")
    try:
        # owner 创建数据集 + 用例
        created = client.post(
            "/api/v1/agent/evals/datasets", json={"name": "私有评测集"}, headers=owner_h
        )
        assert created.status_code == 200, created.text
        ds_id = created.json()["id"]

        case = client.post(
            f"/api/v1/agent/evals/datasets/{ds_id}/cases",
            json={"input": "hi", "expected": {}},
            headers=owner_h,
        )
        assert case.status_code == 200, case.text
        case_id = case.json()["id"]

        # 他人：列表看不到、详情/添加/删除均 404
        assert all(
            d["id"] != ds_id
            for d in client.get("/api/v1/agent/evals/datasets", headers=other_h).json()["items"]
        )
        assert client.get(f"/api/v1/agent/evals/datasets/{ds_id}", headers=other_h).status_code == 404
        assert client.post(
            f"/api/v1/agent/evals/datasets/{ds_id}/cases",
            json={"input": "inject", "expected": {}},
            headers=other_h,
        ).status_code == 404
        assert client.delete(f"/api/v1/agent/evals/cases/{case_id}", headers=other_h).status_code == 404
        assert client.delete(f"/api/v1/agent/evals/datasets/{ds_id}", headers=other_h).status_code == 404

        # owner 本人仍可正常操作
        assert client.get(f"/api/v1/agent/evals/datasets/{ds_id}", headers=owner_h).status_code == 200
        assert client.delete(f"/api/v1/agent/evals/cases/{case_id}", headers=owner_h).status_code == 200

        # 管理员可代管：能看到并删除他人数据集
        assert client.get(f"/api/v1/agent/evals/datasets/{ds_id}", headers=admin_h).status_code == 200
        assert client.delete(f"/api/v1/agent/evals/datasets/{ds_id}", headers=admin_h).status_code == 200
    finally:
        _cleanup([owner_id, other_id, admin_id])
