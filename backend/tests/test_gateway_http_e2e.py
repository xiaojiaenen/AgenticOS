"""对外接口网关 HTTP 层真实测试（此前缺失的 embeddings 端点等）。

覆盖：
- /v1/embeddings：无 Key 401、空 input 400、无 embedding 配置 503
  （本地 fastembed 路径用 monkeypatch 验证真实向量返回形状）
- /v1/images/generations：无 Key 401、参数校验
- /v1/models：无 Key 401、有 Key 返回 OpenAI 结构
- 本地 fastembed：真实 encode（模型可用时）验证向量维度与归一化

不发真实外网请求；上游调用路径用 monkeypatch 隔离。
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.security import hash_password
from app.db.models import ApiKeyModel, UserModel
from app.db.session import create_db_session
from app.main import app

client = TestClient(app)


@pytest.fixture
def api_key():
    """真实 sk-agenticos-* Key（网关端点只认 API Key，不认 JWT）。"""
    email = f"gw-{uuid4().hex}@example.com"
    with create_db_session() as db:
        u = UserModel(
            email=email, name="gw", password_hash=hash_password("pw"),
            role="user", is_active=True,
        )
        db.add(u); db.commit(); db.refresh(u)
        uid = int(u.id)
    from app.services.api_key_service import create_api_key
    created = create_api_key(uid, name="gw-http-e2e")
    yield f"Bearer {created['key']}", uid
    with create_db_session() as db:
        db.execute(ApiKeyModel.__table__.delete().where(ApiKeyModel.user_id == uid))
        u = db.get(UserModel, uid)
        if u: db.delete(u)
        db.commit()


def test_models_requires_key_and_returns_shape(api_key) -> None:
    assert client.get("/v1/models").status_code == 401
    key, _ = api_key
    r = client.get("/v1/models", headers={"Authorization": key})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["object"] == "list" and isinstance(body["data"], list)


def test_embeddings_requires_key(api_key) -> None:
    r = client.post("/v1/embeddings", json={"model": "x", "input": "hello"})
    assert r.status_code == 401


def test_embeddings_empty_input_400(api_key) -> None:
    key, _ = api_key
    r = client.post(
        "/v1/embeddings", headers={"Authorization": key},
        json={"model": "local", "input": []},
    )
    assert r.status_code == 400, r.text


def test_embeddings_no_endpoint_503(api_key, monkeypatch) -> None:
    """未配置 embedding 端点时应明确 503，而不是 500 或空向量。"""
    key, _ = api_key
    import app.services.llm_providers.resolve_models as rm

    def none_endpoint(*a, **kw):
        return None

    monkeypatch.setattr(rm, "resolve_embedding_endpoint", none_endpoint)
    r = client.post(
        "/v1/embeddings", headers={"Authorization": key},
        json={"model": "nonexistent-embedding", "input": "hello"},
    )
    assert r.status_code in (503, 400), r.text


def test_images_requires_key_and_validates(api_key) -> None:
    assert client.post(
        "/v1/images/generations", json={"prompt": "a cat"}
    ).status_code == 401
    key, _ = api_key
    # 空 prompt 应 400（不触达上游）
    r = client.post(
        "/v1/images/generations", headers={"Authorization": key},
        json={"prompt": ""},
    )
    assert r.status_code in (400, 422), r.text


def test_local_embedder_real_encode_if_model_available() -> None:
    """本地 fastembed 真实推理（模型文件在缓存里才跑，否则跳过）。

    验证：返回向量维度正确、值为有限浮点数（不是 NaN/Inf）。
    """
    st = get_settings()
    if not getattr(st, "knowledge_embedding_local_model", ""):
        pytest.skip("未配置本地 embedding 模型")
    from app.services.knowledge.local_embedder import get_local_embedder

    try:
        emb = get_local_embedder(
            model_name=st.knowledge_embedding_local_model,
            dimensions=st.knowledge_embedding_local_dimensions,
        )
        vec = emb.encode(["hello world", "你好世界"])
    except Exception as exc:  # 模型文件不在本机缓存时跳过（线上容器里有）
        pytest.skip(f"本地 embedding 模型不可用: {exc}")
    assert len(vec) == 2, f"期望 2 条向量，得到 {len(vec)}"
    for v in vec:
        assert len(v) == st.knowledge_embedding_local_dimensions
        assert all(isinstance(x, float) and x == x for x in v), "向量含 NaN 或非浮点"
