"""AI 提供商层测试。

覆盖四类风险，每一类都对应一个真实会出问题的地方：

1. **解析优先级**：DB 默认 > DB 首个启用 > 环境变量兜底。顺序错了会出现
   「配了新提供商但还在用旧地址」这种最难排查的症状。
2. **密钥不进响应**：``to_public_dict`` / 凭据状态一旦泄露密文或尾部片段，
   一个只读管理员就能把全站凭据捞走。
3. **Cookie 认证构建**：企业网关必须构造出带 ``Cookie`` 头的适配器，且
   登录态失效时**不能**静默用一个空 Key 去打上游。
4. **过期判定不信 status**：``status=active`` + 已过期 = 不可用。只查 status
   是旧实现的 bug，会让每次请求都撞一次 401 再触发重登。
"""

from __future__ import annotations

from datetime import timedelta

import pathlib

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from app.services.agent.native.types import LLMError

from app.core.security import create_access_token
from app.core.timezone import app_now
from app.db.models import LlmProviderCredentialModel, LlmProviderModel, UserModel
from app.db.session import create_db_session
from app.main import app

client = TestClient(app)

ADMIN_EMAIL = "llm-provider-admin@agenticos.dev"

# token 的 ``sub`` 是用户 id 的字符串形式（见 deps.get_current_user），
# 不能塞 email —— 那样会直接 401「登录凭证无效」。
_ADMIN_ID: dict[str, int] = {}


@pytest.fixture(scope="module", autouse=True)
def _admin_user():
    """建一个管理员；endpoint 全部走 require_admin。"""
    from tests.conftest import safe_delete_users

    safe_delete_users(ADMIN_EMAIL)
    with create_db_session() as db:
        user = UserModel(
            email=ADMIN_EMAIL,
            name="Provider Admin",
            password_hash="x",
            role="admin",
            is_active=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        _ADMIN_ID["id"] = user.id
    yield
    safe_delete_users(ADMIN_EMAIL)


@pytest.fixture(autouse=True)
def _clean_providers():
    """每个用例从空表开始：提供商是全局单例，残留会污染解析断言。"""

    def _wipe() -> None:
        with create_db_session() as db:
            db.execute(delete(LlmProviderCredentialModel))
            db.execute(delete(LlmProviderModel))
            db.commit()
        from app.services.llm_providers.spec import invalidate_cache

        invalidate_cache()

    _wipe()
    yield
    _wipe()


def _auth_headers() -> dict[str, str]:
    from app.core.config import get_settings

    settings = get_settings()
    token = create_access_token(
        {"sub": str(_ADMIN_ID["id"])},
        secret=settings.auth_secret_key,
        expires_in_seconds=settings.auth_token_expire_minutes * 60,
    )
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# 1. 解析优先级
# ---------------------------------------------------------------------------


def test_falls_back_to_env_when_no_provider():
    """一个提供商都没建时，必须回落环境变量 —— 存量部署不能因为加表就开不了机。"""
    from app.services.llm_providers.spec import ENV_PROVIDER_SLUG, resolve_active_provider

    spec = resolve_active_provider()
    assert spec.slug == ENV_PROVIDER_SLUG
    assert spec.source == "env"


def test_default_provider_wins_over_first_enabled():
    from app.services.llm_providers.spec import (
        create_provider,
        resolve_active_provider,
    )

    with create_db_session() as db:
        create_provider(
            db, name="A", slug="a", provider_type="openai_compatible",
            base_url="https://a.example.com", model="m-a", api_key="key-a",
            is_default=True,
        )
        create_provider(
            db, name="B", slug="b", provider_type="openai_compatible",
            base_url="https://b.example.com", model="m-b", api_key="key-b",
            is_default=False,
        )
        db.commit()

    assert resolve_active_provider().slug == "a"


def test_disabled_default_provider_is_skipped():
    """默认提供商被停用后，不能继续拿它当生效项。"""
    from app.services.llm_providers.spec import (
        create_provider,
        resolve_active_provider,
        set_default_provider,
        update_provider,
    )

    with create_db_session() as db:
        first = create_provider(
            db, name="A", slug="a", provider_type="openai_compatible",
            base_url="https://a.example.com", model="m-a", api_key="key-a",
            is_default=True,
        )
        second = create_provider(
            db, name="B", slug="b", provider_type="openai_compatible",
            base_url="https://b.example.com", model="m-b", api_key="key-b",
        )
        db.commit()
        # 先把默认让给 B，再把 B 停用：此时既没有启用的默认，也不该回到 A？
        # 期望：B 停了就落到「第一个启用的」= A。这比「无提供商可用」合理。
        set_default_provider(db, second.id)
        update_provider(db, second, fields={"enabled": False})
        db.commit()
        assert first.id != second.id

    assert resolve_active_provider().slug == "a"


def test_first_provider_auto_becomes_default():
    """建了第一个提供商但没勾默认时自动接管，避免「建了却没人用」。"""
    from app.services.llm_providers.spec import create_provider

    with create_db_session() as db:
        row = create_provider(
            db, name="只有这一个", slug="only", provider_type="openai_compatible",
            base_url="https://only.example.com", model="m", api_key="k",
        )
        db.commit()
        assert row.is_default is True


def test_default_is_globally_unique():
    from app.services.llm_providers.spec import (
        create_provider,
        set_default_provider,
    )

    with create_db_session() as db:
        a = create_provider(
            db, name="A", slug="a", provider_type="openai_compatible",
            base_url="https://a.example.com", model="m", api_key="k", is_default=True,
        )
        b = create_provider(
            db, name="B", slug="b", provider_type="openai_compatible",
            base_url="https://b.example.com", model="m", api_key="k",
        )
        db.commit()
        set_default_provider(db, b.id)
        db.commit()
        db.refresh(a)
        assert a.is_default is False
        assert b.is_default is True


def test_cannot_set_disabled_provider_as_default():
    from app.services.llm_providers.spec import (
        ProviderConfigError,
        create_provider,
        set_default_provider,
    )

    with create_db_session() as db:
        row = create_provider(
            db, name="停用的", slug="off", provider_type="openai_compatible",
            base_url="https://off.example.com", model="m", api_key="k", enabled=False,
        )
        db.commit()
        with pytest.raises(ProviderConfigError, match="停用"):
            set_default_provider(db, row.id)


# ---------------------------------------------------------------------------
# 2. 密钥不外泄
# ---------------------------------------------------------------------------


def test_public_dict_never_exposes_secrets():
    from app.services.llm_providers.spec import create_provider, to_public_dict

    secret = "sk-super-secret-value-123456"
    with create_db_session() as db:
        row = create_provider(
            db, name="A", slug="a", provider_type="openai_compatible",
            base_url="https://a.example.com", model="m", api_key=secret,
        )
        db.commit()
        payload = to_public_dict(row)

    blob = str(payload)
    assert secret not in blob
    # 连尾部片段都不能有：尾部 4 位足够做撞库验证
    assert secret[-4:] not in blob
    assert payload["has_api_key"] is True


def test_api_key_is_encrypted_at_rest():
    from app.services.llm_providers.spec import create_provider

    secret = "sk-plaintext-should-not-appear"
    with create_db_session() as db:
        row = create_provider(
            db, name="A", slug="a", provider_type="openai_compatible",
            base_url="https://a.example.com", model="m", api_key=secret,
        )
        db.commit()
        db.refresh(row)
        assert row.api_key_encrypted != secret
        assert secret not in (row.api_key_encrypted or "")


def test_credential_status_never_exposes_password_or_cookie():
    from app.services.llm_providers import credentials
    from app.services.llm_providers.spec import (
        create_provider,
        credential_status_dict,
    )

    with create_db_session() as db:
        row = create_provider(
            db, name="网关", slug="gw", provider_type="enterprise_cookie",
            base_url="https://gw.example.com",
        )
        db.commit()
        credentials.save_credentials(
            db, row.id, username="zhangsan", password="P@ssw0rd-should-not-leak",
            login_url="https://gw.example.com/login",
        )
        db.commit()
        status = credential_status_dict(credentials.get_credential(db, row.id))

    blob = str(status)
    assert "P@ssw0rd-should-not-leak" not in blob
    assert status["username"] == "zhangsan"
    assert status["has_password"] is True


def test_update_with_empty_api_key_clears_it():
    """前端不回显 Key，如果「空 = 不变」，泄露的 Key 就永远删不掉。"""
    from app.services.llm_providers.spec import create_provider, update_provider

    with create_db_session() as db:
        row = create_provider(
            db, name="A", slug="a", provider_type="openai_compatible",
            base_url="https://a.example.com", model="m", api_key="sk-original",
        )
        db.commit()
        assert row.api_key_encrypted

        update_provider(db, row, fields={"api_key": ""})
        db.commit()
        assert not row.api_key_encrypted


def test_update_without_api_key_field_keeps_it():
    from app.services.llm_providers.spec import create_provider, update_provider

    with create_db_session() as db:
        row = create_provider(
            db, name="A", slug="a", provider_type="openai_compatible",
            base_url="https://a.example.com", model="m", api_key="sk-original",
        )
        db.commit()
        before = row.api_key_encrypted
        update_provider(db, row, fields={"name": "改了名字"})
        db.commit()
        assert row.api_key_encrypted == before


# ---------------------------------------------------------------------------
# 3. 构建与登录态
# ---------------------------------------------------------------------------


def test_build_gateway_for_api_key_provider():
    from app.services.llm_providers.runtime import build_gateway
    from app.services.llm_providers.spec import ProviderSpec

    spec = ProviderSpec(
        name="A", slug="a", provider_type="openai_compatible",
        base_url="https://a.example.com", model="model-a", api_key="sk-x",
    )
    gateway = build_gateway(spec, max_tokens=256, timeout=30)
    assert gateway.model_name == "model-a"
    assert "a.example.com" in str(gateway.client.base_url)


def test_build_gateway_injects_cookie_header():
    from app.services.llm_providers import credentials
    from app.services.llm_providers.runtime import build_gateway
    from app.services.llm_providers.spec import create_provider, spec_from_row

    with create_db_session() as db:
        row = create_provider(
            db, name="网关", slug="gw", provider_type="enterprise_cookie",
            base_url="https://gw.example.com", model="gw-model",
        )
        db.commit()
        credentials.save_manual_cookie(db, row.id, cookie="session=abc; token=xyz")
        db.commit()
        spec = spec_from_row(row)

    gateway = build_gateway(spec, max_tokens=256, timeout=30)
    headers = gateway.client.default_headers
    assert headers.get("Cookie") == "session=abc; token=xyz"


def test_cookie_gateway_carries_config_and_request_fields():
    """Cookie 网关必须携带完整采样参数与流式选项（原父类 __init__ 语义移植）。"""
    from app.services.llm_providers.presets import TransportOptions
    from app.services.llm_providers.runtime import _build_cookie_gateway

    gateway = _build_cookie_gateway(
        cookie="session=abc",
        model="gw-model",
        base_url="https://gw.example.com/v1",
        transport=TransportOptions(insecure_tls=True, max_retries=1),
        timeout=15.0,
        temperature=0.2,
    )

    # 请求体必须带 max_tokens 与 stream_options（include_usage）
    from app.services.agent.native.types import BaseMessage as Message

    request = gateway._build_request([Message(role="user", content="hi")], None, stream=True)
    assert request.get("max_tokens") == 4096
    assert request.get("stream_options") == {"include_usage": True}
    assert request.get("temperature") == 0.2
    assert gateway.client.default_headers.get("Cookie") == "session=abc"


def test_build_gateway_refuses_enterprise_without_cookie():
    """Cookie 缺失时必须抛错，不能拿空 Key 去打上游后静默失败。"""
    from app.services.llm_providers.runtime import ProviderUnavailable, build_gateway
    from app.services.llm_providers.spec import create_provider, spec_from_row

    with create_db_session() as db:
        row = create_provider(
            db, name="网关", slug="gw", provider_type="enterprise_cookie",
            base_url="https://gw.example.com",
        )
        db.commit()
        spec = spec_from_row(row)

    with pytest.raises(ProviderUnavailable, match="登录态不可用"):
        build_gateway(spec, max_tokens=256, timeout=30)


def test_build_gateway_refuses_api_key_provider_without_key():
    from app.services.llm_providers.runtime import ProviderUnavailable, build_gateway
    from app.services.llm_providers.spec import ProviderSpec

    spec = ProviderSpec(
        name="A", slug="a", provider_type="openai_compatible",
        base_url="https://a.example.com", model="m", api_key=None,
    )
    with pytest.raises(ProviderUnavailable, match="API Key"):
        build_gateway(spec, max_tokens=256, timeout=30)


def test_expired_cookie_is_treated_as_unusable():
    """``status=active`` 但已过期 = 不可用。只看 status 是旧实现的 bug。"""
    from app.services.llm_providers import credentials
    from app.services.llm_providers.spec import create_provider

    with create_db_session() as db:
        row = create_provider(
            db, name="网关", slug="gw", provider_type="enterprise_cookie",
            base_url="https://gw.example.com",
        )
        db.commit()
        credentials.save_manual_cookie(
            db, row.id, cookie="session=old",
            expire_at=app_now() - timedelta(minutes=1),
        )
        db.commit()
        provider_id = row.id

    assert credentials.get_active_cookie(provider_id) is None


def test_status_dict_reports_expired_even_if_status_is_active():
    from app.services.llm_providers import credentials
    from app.services.llm_providers.spec import (
        create_provider,
        credential_status_dict,
    )

    with create_db_session() as db:
        row = create_provider(
            db, name="网关", slug="gw", provider_type="enterprise_cookie",
            base_url="https://gw.example.com",
        )
        db.commit()
        credential = credentials.save_manual_cookie(
            db, row.id, cookie="session=old",
            expire_at=app_now() - timedelta(minutes=1),
        )
        db.commit()
        status = credential_status_dict(credential)

    assert status["status"] == "expired"


def test_needs_refresh_true_when_password_set_but_cookie_missing():
    """有账号密码但没有 Cookie（或从未登录成功）时必须续期。

    注意「连凭据行都没有」是另一回事：没有账号密码就没有登录的原料，
    定时任务应当跳过而不是每 20 分钟失败一次。
    """
    from app.services.llm_providers import credentials
    from app.services.llm_providers.spec import create_provider

    with create_db_session() as db:
        row = create_provider(
            db, name="网关", slug="gw", provider_type="enterprise_cookie",
            base_url="https://gw.example.com",
        )
        db.commit()
        credentials.save_credentials(
            db, row.id, username="u", password="p",
            login_url="https://gw.example.com/login",
        )
        db.commit()
        provider_id = row.id

    assert credentials.needs_refresh(provider_id) is True


def test_needs_refresh_false_when_no_credential_at_all():
    """没有凭据行 = 没有登录原料，cron 不该反复失败。"""
    from app.services.llm_providers import credentials
    from app.services.llm_providers.spec import create_provider

    with create_db_session() as db:
        row = create_provider(
            db, name="网关", slug="gw", provider_type="enterprise_cookie",
            base_url="https://gw.example.com",
        )
        db.commit()
        provider_id = row.id

    assert credentials.needs_refresh(provider_id) is False


def test_disabled_first_provider_does_not_break_creation():
    """先建一个「暂不启用」的提供商不能抛错，也不能抢走默认位。"""
    from app.services.llm_providers.spec import create_provider

    with create_db_session() as db:
        row = create_provider(
            db, name="备用", slug="standby", provider_type="openai_compatible",
            base_url="https://standby.example.com", model="m", api_key="k",
            enabled=False,
        )
        db.commit()
        assert row.is_default is False


def test_needs_refresh_false_when_fresh_and_auto_refresh_off():
    from app.services.llm_providers import credentials
    from app.services.llm_providers.spec import create_provider

    with create_db_session() as db:
        row = create_provider(
            db, name="网关", slug="gw", provider_type="enterprise_cookie",
            base_url="https://gw.example.com",
        )
        db.commit()
        credentials.save_credentials(
            db, row.id, username="u", password="p",
            login_url="https://gw.example.com/login", auto_refresh=False,
        )
        credentials.save_manual_cookie(db, row.id, cookie="session=fresh")
        db.commit()
        provider_id = row.id

    # auto_refresh=False 时定时任务不应碰它
    assert credentials.needs_refresh(provider_id) is False


def test_passing_new_password_invalidates_old_cookie():
    """换密码后旧 Cookie 承载的是旧身份，必须作废。"""
    from app.services.llm_providers import credentials
    from app.services.llm_providers.spec import create_provider

    with create_db_session() as db:
        row = create_provider(
            db, name="网关", slug="gw", provider_type="enterprise_cookie",
            base_url="https://gw.example.com",
        )
        db.commit()
        credentials.save_credentials(db, row.id, username="u", password="old")
        credentials.save_manual_cookie(db, row.id, cookie="session=stale")
        db.commit()
        assert credentials.get_active_cookie(row.id) is not None

        credentials.save_credentials(db, row.id, username="u", password="new")
        db.commit()
        assert credentials.get_active_cookie(row.id) is None


# ---------------------------------------------------------------------------
# 4. 端点
# ---------------------------------------------------------------------------


def test_provider_crud_endpoints():
    headers = _auth_headers()

    created = client.post(
        "/api/v1/settings/llm-providers",
        json={
            "name": "DeepSeek",
            "slug": "deepseek",
            "provider_type": "openai_compatible",
            "base_url": "https://api.deepseek.com",
            "model": "deepseek-chat",
            "api_key": "sk-endpoint-secret",
            "is_default": True,
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text
    payload = created.json()
    assert "sk-endpoint-secret" not in created.text
    assert payload["has_api_key"] is True
    provider_id = payload["id"]

    listed = client.get("/api/v1/settings/llm-providers", headers=headers)
    assert listed.status_code == 200
    body = listed.json()
    assert len(body["items"]) == 1
    assert body["active"]["slug"] == "deepseek"
    assert "sk-endpoint-secret" not in listed.text

    patched = client.patch(
        f"/api/v1/settings/llm-providers/{provider_id}",
        json={"model": "deepseek-reasoner"},
        headers=headers,
    )
    assert patched.status_code == 200
    assert patched.json()["model"] == "deepseek-reasoner"

    removed = client.delete(
        f"/api/v1/settings/llm-providers/{provider_id}", headers=headers
    )
    assert removed.status_code == 204


def test_duplicate_slug_is_rejected():
    headers = _auth_headers()
    body = {
        "name": "A", "slug": "same", "provider_type": "openai_compatible",
        "base_url": "https://a.example.com", "model": "m", "api_key": "k",
    }
    assert client.post(
        "/api/v1/settings/llm-providers", json=body, headers=headers
    ).status_code == 201
    second = client.post(
        "/api/v1/settings/llm-providers", json=body, headers=headers
    )
    assert second.status_code == 400
    assert "slug" in second.json()["detail"]


def test_non_admin_cannot_manage_providers():
    from tests.conftest import safe_delete_users

    email = "llm-provider-plain@agenticos.dev"
    safe_delete_users(email)
    with create_db_session() as db:
        user = UserModel(
            email=email, name="Plain", password_hash="x",
            role="user", is_active=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        plain_id = user.id
    try:
        from app.core.config import get_settings

        settings = get_settings()
        token = create_access_token(
            {"sub": str(plain_id)},
            secret=settings.auth_secret_key,
            expires_in_seconds=settings.auth_token_expire_minutes * 60,
        )
        resp = client.get(
            "/api/v1/settings/llm-providers",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 403
    finally:
        safe_delete_users(email)


def test_enterprise_only_credential_endpoint():
    """给 API Key 类型提供商配登录凭据应被拒绝，而不是静默写入无用行。"""
    headers = _auth_headers()
    created = client.post(
        "/api/v1/settings/llm-providers",
        json={
            "name": "API", "slug": "api-only", "provider_type": "openai_compatible",
            "base_url": "https://a.example.com", "model": "m", "api_key": "k",
        },
        headers=headers,
    )
    provider_id = created.json()["id"]
    resp = client.put(
        f"/api/v1/settings/llm-providers/{provider_id}/credential",
        json={"username": "u", "password": "p"},
        headers=headers,
    )
    assert resp.status_code == 400
    assert "企业网关" in resp.json()["detail"]


def test_manual_cookie_endpoint_rejects_malformed_cookie():
    headers = _auth_headers()
    created = client.post(
        "/api/v1/settings/llm-providers",
        json={
            "name": "网关", "slug": "gw", "provider_type": "enterprise_cookie",
            "base_url": "https://gw.example.com",
        },
        headers=headers,
    )
    provider_id = created.json()["id"]
    resp = client.put(
        f"/api/v1/settings/llm-providers/{provider_id}/credential/cookie",
        json={"cookie": "这不是cookie"},
        headers=headers,
    )
    assert resp.status_code == 400
    assert "格式" in resp.json()["detail"]


def test_manual_cookie_endpoint_accepts_valid_cookie():
    headers = _auth_headers()
    created = client.post(
        "/api/v1/settings/llm-providers",
        json={
            "name": "网关", "slug": "gw", "provider_type": "enterprise_cookie",
            "base_url": "https://gw.example.com",
        },
        headers=headers,
    )
    provider_id = created.json()["id"]
    resp = client.put(
        f"/api/v1/settings/llm-providers/{provider_id}/credential/cookie",
        json={"cookie": "session=abc; token=xyz"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["has_cookie"] is True
    assert body["status"] == "active"
    # 响应里不能出现 Cookie 内容
    assert "session=abc" not in resp.text


def test_import_env_endpoint_creates_provider():
    headers = _auth_headers()
    resp = client.post(
        "/api/v1/settings/llm-providers/import-env", headers=headers
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["slug"] == "env-import"
    # 环境变量里的 dummy key 不该明文出现
    assert "test-dummy-key" not in resp.text


def test_provider_operations_are_audited():
    """提供商配置等于「全站用哪个模型 + 凭据是什么」，必须可追溯。"""
    from app.db.models import AuditLogModel

    headers = _auth_headers()
    created = client.post(
        "/api/v1/settings/llm-providers",
        json={
            "name": "审计", "slug": "audit-check",
            "provider_type": "openai_compatible",
            "base_url": "https://a.example.com", "model": "m", "api_key": "sk-secret",
        },
        headers=headers,
    )
    assert created.status_code == 201
    provider_id = created.json()["id"]

    with create_db_session() as db:
        actions = set(
            db.scalars(
                select(AuditLogModel.action).where(
                    AuditLogModel.resource_type == "llm_provider",
                    # resource_id 是 String 列：传 int 在 SQLite 上能隐式比较，
                    # PG 会直接报 `character varying = integer`。
                    AuditLogModel.resource_id == str(provider_id),
                )
            ).all()
        )
        details = [
            row.detail_json
            for row in db.scalars(
                select(AuditLogModel).where(
                    AuditLogModel.resource_type == "llm_provider",
                    AuditLogModel.resource_id == str(provider_id),
                )
            ).all()
        ]

    assert "llm_provider.create" in actions
    # 审计只记「有没有配 Key」，不记 Key 本身
    assert all("sk-secret" not in (d or "") for d in details)


# ---------------------------------------------------------------------------
# 5. 账号池 / 模型目录 / 用途绑定（端点）
# ---------------------------------------------------------------------------


def _create_cookie_provider(preset: str | None = None, slug: str = "gw") -> int:
    body = {
        "name": "网关", "slug": slug, "provider_type": "enterprise_cookie",
        "base_url": "https://gw.example.com",
    }
    if preset:
        body = {"name": "Acme", "slug": "bt", "provider_type": "", "base_url": "", "preset": preset}
    resp = client.post("/api/v1/settings/llm-providers", json=body, headers=_auth_headers())
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def test_create_provider_from_preset_endpoint():
    """只选一个预设，地址/类型/登录动作就都齐了 —— 不用照文档抄路径。

    企业网关预设已从公开仓库剥离（改为外部插件加载），这里用测试夹具
    acme 预设走同一条代码路径。
    """
    from app.services.llm_providers import presets as _presets

    _presets.load_external_presets(
        pathlib.Path(__file__).resolve().parent / "fixtures" / "presets"
    )

    resp = client.post(
        "/api/v1/settings/llm-providers",
        json={"name": "Acme 预设", "slug": "bt", "preset": "acme_gateway"},
        headers=_auth_headers(),
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["provider_type"] == "enterprise_cookie"
    assert body["base_url"].endswith("/agents/gateway")
    assert body["needs_cookie"] is True
    assert body["preset"] == "acme_gateway"
    assert body["extra"]["login"]["submit_text"] == "授权并登录"
    assert body["roles"]["chat"] == "acme-chat-v1"


def test_preset_list_is_exposed_in_listing():
    body = client.get("/api/v1/settings/llm-providers", headers=_auth_headers()).json()
    slugs = {item["slug"] for item in body["presets"]}
    assert "acme_gateway" in slugs
    # 只暴露运行时真正会消费的角色。reasoner / vision 已移除 ——
    # 它们没有任何调用方，绑了也不生效，留着只会误导。
    role_values = {item["value"] for item in body["model_roles"]}
    assert role_values >= {"chat", "fast", "image", "embedding"}
    assert "reasoner" not in role_values
    assert "vision" not in role_values


def test_account_pool_crud_endpoints():
    provider_id = _create_cookie_provider()
    base = f"/api/v1/settings/llm-providers/{provider_id}/accounts"

    first = client.post(
        base,
        json={"label": "主力", "username": "u1", "password": "p1", "priority": 10},
        headers=_auth_headers(),
    )
    assert first.status_code == 201, first.text
    # 响应里不能出现密码
    assert "p1" not in first.text
    account_id = first.json()["id"]

    second = client.post(
        base, json={"label": "备用", "username": "u2", "password": "p2"}, headers=_auth_headers()
    )
    assert second.status_code == 201

    listed = client.get(base, headers=_auth_headers()).json()
    assert listed["total"] == 2
    assert listed["active"] == 0  # 都还没登录过
    assert "rotation_policy" in listed

    # 重复用户名应被拒绝（服务层去重，DB 不再有唯一约束兜底）
    dup = client.post(base, json={"username": "u1", "password": "x"}, headers=_auth_headers())
    assert dup.status_code == 400

    patched = client.patch(
        f"{base}/{account_id}", json={"disabled": True, "priority": 5}, headers=_auth_headers()
    )
    assert patched.status_code == 200
    assert patched.json()["disabled"] is True
    assert patched.json()["status"] == "disabled"

    removed = client.delete(f"{base}/{second.json()['id']}", headers=_auth_headers())
    assert removed.status_code == 204
    assert client.get(base, headers=_auth_headers()).json()["total"] == 1


def test_account_cookie_endpoint_targets_specific_account():
    provider_id = _create_cookie_provider()
    base = f"/api/v1/settings/llm-providers/{provider_id}/accounts"
    account_id = client.post(
        base, json={"username": "u1", "password": "p1"}, headers=_auth_headers()
    ).json()["id"]

    resp = client.put(
        f"{base}/{account_id}/cookie",
        json={"cookie": "SESSION=abc; cookie=def"},
        headers=_auth_headers(),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "active"
    assert resp.json()["has_cookie"] is True
    # Cookie 内容不能回显
    assert "SESSION=abc" not in resp.text

    # 账号不属于这个提供商时按不存在处理，避免跨提供商串改
    other_id = _create_cookie_provider(slug="gw-other")
    bad = client.put(
        f"/api/v1/settings/llm-providers/{other_id}/accounts/{account_id}/cookie",
        json={"cookie": "SESSION=x"},
        headers=_auth_headers(),
    )
    assert bad.status_code == 404


def test_model_discovery_endpoint_persists_and_is_idempotent(monkeypatch):
    from app.services.llm_providers import discovery, runtime

    provider_id = _create_cookie_provider()
    with create_db_session() as db:
        from app.services.llm_providers import credentials

        credentials.add_account(db, provider_id, username="u1", password="p1")
        account = credentials.get_credential(db, provider_id)
        credentials.save_manual_cookie(db, provider_id, cookie="SESSION=abc", credential_id=account.id)
        db.commit()

    async def fake_fetch(**kwargs):
        return (
            [
                {"model_key": "qwen3.6-35b", "model_name": "Qwen3.6-35B-A3B",
                 "task_type": "text-generation", "max_tokens": 262144, "extra": {}},
                {"model_key": "qwen-image-21", "model_name": "Qwen-Image-2.1",
                 "task_type": "text-to-image", "max_tokens": None, "extra": {}},
            ],
            {"ok": True, "url": "https://gw.example.com/json/model-configs.json"},
        )

    monkeypatch.setattr(discovery, "fetch_models", fake_fetch)

    url = f"/api/v1/settings/llm-providers/{provider_id}/models"
    first = client.post(f"{url}/discover", headers=_auth_headers())
    assert first.status_code == 200, first.text
    assert first.json()["added"] == 2
    assert first.json()["ok"] is True

    second = client.post(f"{url}/discover", headers=_auth_headers())
    assert second.json()["added"] == 0
    assert second.json()["updated"] == 2

    listed = client.get(url, headers=_auth_headers()).json()
    assert listed["total"] == 2
    names = {item["model_name"] for item in listed["items"]}
    assert "Qwen3.6-35B-A3B" in names
    assert runtime is not None


def test_model_discovery_requires_usable_account():
    """没有可用登录态时不能靠 discover 蒙出模型清单。"""
    provider_id = _create_cookie_provider()
    resp = client.post(
        f"/api/v1/settings/llm-providers/{provider_id}/models/discover", headers=_auth_headers()
    )
    assert resp.status_code == 400
    assert "账号" in resp.json()["detail"]


def test_roles_endpoint_rejects_model_outside_catalog(monkeypatch):
    from app.services.llm_providers import catalog, discovery

    provider_id = _create_cookie_provider()
    with create_db_session() as db:
        catalog.upsert_models(
            db, provider_id,
            [{"model_key": "qwen3.6-35b", "model_name": "Qwen3.6-35B-A3B",
              "task_type": "text-generation"}],
        )
        db.commit()

    ok = client.put(
        f"/api/v1/settings/llm-providers/{provider_id}/roles",
        json={"roles": {"chat": "Qwen3.6-35B-A3B"}},
        headers=_auth_headers(),
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["roles"]["chat"] == "Qwen3.6-35B-A3B"

    # 填 model ID 而不是 name 是最常见的手误，必须在保存时拦住
    bad = client.put(
        f"/api/v1/settings/llm-providers/{provider_id}/roles",
        json={"roles": {"chat": "qwen3.6-35b"}},
        headers=_auth_headers(),
    )
    assert bad.status_code == 400
    assert "目录" in bad.json()["detail"]

    unknown = client.put(
        f"/api/v1/settings/llm-providers/{provider_id}/roles",
        json={"roles": {"dialogue": "x"}},
        headers=_auth_headers(),
    )
    assert unknown.status_code == 400
    assert discovery is not None


# ---------------------------------------------------------------------------
# 6. 探测不能误伤登录态
# ---------------------------------------------------------------------------


def _cookie_spec(provider_id: int):
    from app.services.llm_providers.spec import ProviderSpec

    return ProviderSpec(
        name="网关", slug="gw", provider_type="enterprise_cookie",
        base_url="https://gw.example.com", model="m", provider_id=provider_id,
    )


def test_probe_http_500_does_not_invalidate_cookie(monkeypatch):
    """上游 500 是它自己坏了，不该把我们的 Cookie 判死。

    这是最恶劣的一类误判：点一次「测试」，全站对话立刻停摆，而原因被记成
    「凭据失效」，排查方向完全错。
    """
    from app.services.llm_providers import credentials as cred_module
    from app.services.llm_providers import runtime as runtime_module
    from app.services.llm_providers.credentials import AccountLease

    monkeypatch.setattr(
        cred_module, "acquire",
        lambda provider_id: AccountLease(credential_id=7, cookie="SESSION=ok", label="a"),
    )
    invalidated: list[int] = []
    monkeypatch.setattr(
        cred_module, "mark_cookie_invalid",
        lambda credential_id, reason: invalidated.append(credential_id),
    )

    async def ok_network(spec, transport):
        return {"stage": "network", "ok": True, "elapsed_ms": 1}

    async def boom_registry(spec, transport, headers):
        return (
            {"stage": "auth", "ok": False, "elapsed_ms": 1, "status_code": 500, "message": "boom"},
            [],
        )

    monkeypatch.setattr(runtime_module, "_probe_network", ok_network)
    monkeypatch.setattr(runtime_module, "_probe_registry", boom_registry)

    import asyncio

    result = asyncio.run(runtime_module.test_provider(_cookie_spec(3)))
    assert result["ok"] is False
    assert result["stage"] == "auth"
    assert invalidated == []


def test_probe_401_invalidates_cookie(monkeypatch):
    from app.services.llm_providers import credentials as cred_module
    from app.services.llm_providers import runtime as runtime_module
    from app.services.llm_providers.credentials import AccountLease

    monkeypatch.setattr(
        cred_module, "acquire",
        lambda provider_id: AccountLease(credential_id=7, cookie="SESSION=stale", label="a"),
    )
    invalidated: list[int] = []
    monkeypatch.setattr(
        cred_module, "mark_cookie_invalid",
        lambda credential_id, reason: invalidated.append(credential_id),
    )

    async def ok_network(spec, transport):
        return {"stage": "network", "ok": True, "elapsed_ms": 1}

    async def denied(spec, transport, headers):
        return (
            {"stage": "auth", "ok": False, "elapsed_ms": 1, "status_code": 401, "message": "denied"},
            [],
        )

    monkeypatch.setattr(runtime_module, "_probe_network", ok_network)
    monkeypatch.setattr(runtime_module, "_probe_registry", denied)

    import asyncio

    result = asyncio.run(runtime_module.test_provider(_cookie_spec(3)))
    assert result["ok"] is False
    assert invalidated == [7]


def test_probe_reports_unusable_when_pool_is_empty(monkeypatch):
    from app.services.llm_providers import credentials as cred_module
    from app.services.llm_providers import runtime as runtime_module

    monkeypatch.setattr(cred_module, "acquire", lambda provider_id: None)

    import asyncio

    result = asyncio.run(runtime_module.test_provider(_cookie_spec(3)))
    assert result["ok"] is False
    assert "账号" in result["message"]


# ---------------------------------------------------------------------------
# 7. 标准 OpenAI 响应的消费方式
#    该网关的响应体与 OpenAI 一致（reasoning_content / tool_calls / usage），
#    所以这一组测的不是「适配」而是「我们有没有把它读全」。
# ---------------------------------------------------------------------------


def _delta_chunk(content: str = "", reasoning: str | None = None, finish: str | None = None):
    import types

    delta = types.SimpleNamespace(
        content=content, reasoning_content=reasoning, tool_calls=None
    )
    return types.SimpleNamespace(
        choices=[types.SimpleNamespace(delta=delta, finish_reason=finish)], usage=None
    )


def _usage_only_chunk():
    """``stream_options.include_usage`` 的收尾帧：choices 为空，只有 usage。"""
    import types

    return types.SimpleNamespace(
        choices=[],
        usage=types.SimpleNamespace(prompt_tokens=1, completion_tokens=2, total_tokens=3),
    )


def _mock_client(handler):
    import httpx

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _stream_spec():
    from app.services.llm_providers.spec import ProviderSpec

    return ProviderSpec(
        name="网关", slug="gw", provider_type="enterprise_cookie",
        base_url="https://gw.example.com/v1", model="gpt-4o",
    )


def test_stream_probe_fails_when_endpoint_returns_html(monkeypatch):
    """打到 SPA 兜底页时要指出「base_url 少前缀」，而不是只说没收到数据。"""
    import asyncio

    import httpx

    from app.services.llm_providers import runtime as runtime_module

    def handler(request):
        return httpx.Response(
            200, text="<!doctype html><html></html>",
            headers={"content-type": "text/html"},
        )

    monkeypatch.setattr(
        runtime_module, "build_http_client",
        lambda transport, *, timeout: _mock_client(handler),
    )
    result = asyncio.run(
        runtime_module._probe_stream(
            _stream_spec(), runtime_module.resolve_transport({}), {}, model="Qwen3.6-35B-A3B"
        )
    )
    assert result["ok"] is False
    assert "SSE" in result["message"]
    assert "base_url" in (result["hint"] or "")


def test_stream_probe_reads_deltas(monkeypatch):
    import asyncio
    import json

    import httpx

    from app.services.llm_providers import runtime as runtime_module

    body = "".join(
        f"data: {json.dumps({'choices': [{'delta': {'content': piece}}]})}\n\n"
        for piece in ("o", "k")
    ) + "data: [DONE]\n\n"

    def handler(request):
        return httpx.Response(
            200, text=body, headers={"content-type": "text/event-stream"}
        )

    monkeypatch.setattr(
        runtime_module, "build_http_client",
        lambda transport, *, timeout: _mock_client(handler),
    )
    result = asyncio.run(
        runtime_module._probe_stream(
            _stream_spec(), runtime_module.resolve_transport({}), {}, model="Qwen3.6-35B-A3B"
        )
    )
    assert result["ok"] is True
    assert result["content"] == "ok"
    assert result["frames"] == 2


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# 8. 原生网关的三处补强语义（原 adapter.py 移植到 native/gateway.py）
# ---------------------------------------------------------------------------


def _tool_delta_chunk(index: int = 0, call_id: str = "call_1", name: str = "noop"):
    import types

    return types.SimpleNamespace(
        choices=[
            types.SimpleNamespace(
                delta=types.SimpleNamespace(
                    content=None,
                    reasoning_content=None,
                    tool_calls=[
                        types.SimpleNamespace(
                            index=index,
                            id=call_id,
                            function=types.SimpleNamespace(name=name, arguments="{}"),
                        )
                    ],
                ),
                finish_reason=None,
            )
        ],
        usage=None,
    )


def _finish_chunk(reason: str):
    import types

    return types.SimpleNamespace(
        choices=[
            types.SimpleNamespace(
                delta=types.SimpleNamespace(
                    content=None, reasoning_content=None, tool_calls=None
                ),
                finish_reason=reason,
            )
        ],
        usage=None,
    )


def _token_chunk(text: str):
    import types

    return types.SimpleNamespace(
        choices=[
            types.SimpleNamespace(
                delta=types.SimpleNamespace(
                    content=text, reasoning_content=None, tool_calls=None
                ),
                finish_reason=None,
            )
        ],
        usage=None,
    )


def _usage_only_chunk():
    import types

    return types.SimpleNamespace(
        choices=[],
        usage=types.SimpleNamespace(prompt_tokens=1, completion_tokens=2, total_tokens=3),
    )


def _empty_delta_chunk():
    """无任何内容的空 delta 帧（provider 长连接/keepalive 常见）。"""
    import types

    return types.SimpleNamespace(
        choices=[
            types.SimpleNamespace(
                delta=types.SimpleNamespace(
                    content=None, reasoning_content=None, tool_calls=None
                ),
                finish_reason=None,
            )
        ],
        usage=None,
    )


def _tool_arg_delta_chunk(fragment: str, *, call_id: str = "call_m", name: str = "calculate", index: int = 0):
    """单个 tool_call 的增量 args 分片（首带 id/name，后续帧可省略）。"""
    import types

    return types.SimpleNamespace(
        choices=[
            types.SimpleNamespace(
                delta=types.SimpleNamespace(
                    content=None,
                    reasoning_content=None,
                    tool_calls=[
                        types.SimpleNamespace(
                            index=index,
                            id=call_id,
                            function=types.SimpleNamespace(name=name, arguments=fragment),
                        )
                    ],
                ),
                finish_reason=None,
            )
        ],
        usage=None,
    )


def _mock_native_gateway(scripts, retry_attempts=1):
    """构造 mock 了 openai client 的 NativeLLMGateway。

    scripts: 每项是一次尝试的 chunk 列表（可含 Exception 表示该次直接抛错）。
    """
    from app.services.agent.native.gateway import NativeLLMGateway

    gateway = NativeLLMGateway({
        "provider": "openai", "api_key": "k", "model": "m",
        "retry": {"max_attempts": 1},
    })
    state = {"attempt": 0}

    class _FakeCompletions:
        @staticmethod
        async def create(**request):
            script = scripts[min(state["attempt"], len(scripts) - 1)]
            state["attempt"] += 1

            async def gen():
                for item in script:
                    if isinstance(item, Exception):
                        raise item
                    yield item

            return gen()

    gateway.client.chat.completions = _FakeCompletions()
    return gateway, state


def test_streaming_usage_reaches_the_caller():
    """usage 收尾帧必须透传到调用方（原 usage 收尾帧被吞缺陷的修复语义）。"""
    import asyncio

    gateway, _ = _mock_native_gateway([
        [_token_chunk("ok"), _finish_chunk("stop"), _usage_only_chunk()],
    ])

    async def consume():
        from app.services.agent.native.types import BaseMessage as Message

        stream = await gateway.generate([Message(role="user", content="hi")], stream=True)
        return [chunk async for chunk in stream]

    chunks = asyncio.run(consume())
    assert "".join(c.content for c in chunks) == "ok"
    usage_frames = [c.usage for c in chunks if c.usage]
    assert usage_frames and usage_frames[-1]["total_tokens"] == 3


def test_usage_not_repeated_on_empty_delta_frames():
    """usage-only 帧之后的空 delta 帧不得再携带 usage。

    回归：旧实现用 `usage_final is not None` 判断，一旦拿到 usage 就永久
    为真，后续每个空帧都重复 emit；下游 AIMessageChunk 合并会把所有帧的
    usage 累加，造成重复计费。"""
    import asyncio

    gateway, _ = _mock_native_gateway([
        [
            _token_chunk("ok"),
            _finish_chunk("stop"),
            _usage_only_chunk(),
            _empty_delta_chunk(),
            _empty_delta_chunk(),
        ],
    ])

    async def consume():
        from app.services.agent.native.types import BaseMessage as Message

        stream = await gateway.generate([Message(role="user", content="hi")], stream=True)
        return [chunk async for chunk in stream]

    chunks = asyncio.run(consume())
    usage_frames = [c for c in chunks if c.usage]
    assert len(usage_frames) == 1, f"usage 只应下发一次，实际 {len(usage_frames)} 帧：{[c.usage for c in chunks]}"
    assert usage_frames[0].usage["total_tokens"] == 3
    # 空帧必须被整帧跳过（无 content/tool/finish/usage 的帧不应到达下游）
    empty_frames = [c for c in chunks if not (c.content or c.reasoning_content or c.tool_calls_delta or c.finish_reason or c.usage)]
    assert not empty_frames


def test_tool_calls_survive_nonstandard_finish_reason():
    """收尾帧给 stop 而非 tool_calls 时工具调用不能被丢弃（原缺陷修复语义）。"""
    import asyncio

    gateway, _ = _mock_native_gateway([
        [_tool_delta_chunk(), _finish_chunk("stop")],
    ])

    async def consume():
        from app.services.agent.native.types import BaseMessage as Message

        stream = await gateway.generate([Message(role="user", content="hi")], stream=True)
        return [chunk async for chunk in stream]

    chunks = asyncio.run(consume())
    complete = [c.tool_calls_complete for c in chunks if c.tool_calls_complete]
    assert complete, "工具调用被静默丢弃了"
    assert complete[0][0].function.name == "noop"


def test_multiframe_tool_arguments_merge_without_duplication():
    """多帧（>=3）tool_call 的 args 分片必须拼成完整 JSON，无重复。

    回归：gateway 内部把 slot["arguments"] 累积从 str += 改成 list+join；
    tool_calls_delta 的 wire 契约（携带全量累积快照）不能变，下游据此做
    增量换算。最终 tool_calls_complete 里的 args 必须是完整且不重复的。
    """
    import asyncio
    import json

    full = {"expression": "12*34", "note": "中文&符号"}
    full_text = json.dumps(full, ensure_ascii=False)
    # 4 帧切片，逐帧下发（首帧带 id/name，后续帧省略 name 由网关保留）
    cut1 = len(full_text) // 4
    cut2 = len(full_text) // 2
    cut3 = 3 * len(full_text) // 4
    pieces = [full_text[:cut1], full_text[cut1:cut2], full_text[cut2:cut3], full_text[cut3:]]
    assert len(pieces) >= 3 and all(pieces)

    gateway, _ = _mock_native_gateway([
        [_tool_arg_delta_chunk(p) for p in pieces] + [_finish_chunk("tool_calls")],
    ])

    async def consume():
        from app.services.agent.native.types import BaseMessage as Message

        stream = await gateway.generate([Message(role="user", content="hi")], stream=True)
        return [chunk async for chunk in stream]

    chunks = asyncio.run(consume())

    # wire 契约：每帧 tool_calls_delta 携带的全量快照逐帧增长，末帧等于完整 JSON
    snapshots = [
        d["arguments"]
        for c in chunks
        for d in (c.tool_calls_delta or [])
    ]
    assert snapshots, "必须下发 tool_calls_delta"
    assert snapshots[-1] == full_text
    assert snapshots == [
        full_text[:cut1],
        full_text[:cut2],
        full_text[:cut3],
        full_text,
    ]

    # 最终聚合出的工具调用参数完整、无重复
    complete = [c.tool_calls_complete for c in chunks if c.tool_calls_complete]
    assert len(complete) == 1
    call = complete[0][0]
    assert call.function.name == "calculate"
    assert call.function.arguments == full


def test_stream_retries_when_nothing_emitted():
    import asyncio

    import openai

    # openai 3.0.98+ 的 _error_request 需要 request.headers，传一个最小 httpx.Request
    import httpx
    _req = httpx.Request("POST", "https://example.com/v1/chat/completions")
    boom = openai.APIConnectionError(request=_req)
    gateway, state = _mock_native_gateway(
        [[boom], [_token_chunk("ok"), _finish_chunk("stop")]],
        retry_attempts=2,
    )

    async def consume():
        from app.services.agent.native.types import BaseMessage as Message

        stream = await gateway.generate([Message(role="user", content="hi")], stream=True)
        return [chunk async for chunk in stream]

    chunks = asyncio.run(consume())
    assert state["attempt"] == 2
    assert "".join(c.content for c in chunks) == "ok"


def test_stream_does_not_retry_after_emitting():
    import asyncio

    import openai

    # openai 3.0.98+ 的 _error_request 需要 request.headers，传一个最小 httpx.Request
    import httpx
    _req = httpx.Request("POST", "https://example.com/v1/chat/completions")
    boom = openai.APIConnectionError(request=_req)
    gateway, state = _mock_native_gateway([[_token_chunk("半句"), boom]], retry_attempts=3)

    async def consume():
        from app.services.agent.native.types import BaseMessage as Message

        stream = await gateway.generate([Message(role="user", content="hi")], stream=True)
        seen = []
        async for chunk in stream:
            seen.append(chunk.content)
        return seen


    with pytest.raises(LLMError) as excinfo:
        asyncio.run(consume())
    assert isinstance(excinfo.value.__cause__, openai.APIConnectionError)
    assert state["attempt"] == 1


def test_non_stream_tolerates_missing_usage():
    """兼容网关省略 usage 时不能整段失败（原缺陷修复语义）。"""
    import asyncio
    import types

    raw = types.SimpleNamespace(
        choices=[
            types.SimpleNamespace(
                message=types.SimpleNamespace(content="ok", reasoning_content=None, tool_calls=None),
                finish_reason="stop",
            )
        ],
        model="m",
        usage=None,
    )

    class _FakeCompletions:
        @staticmethod
        async def create(**request):
            return raw

    gateway, _ = _mock_native_gateway([])
    gateway.client.chat.completions = _FakeCompletions()

    async def consume():
        from app.services.agent.native.types import BaseMessage as Message

        return await gateway.generate([Message(role="user", content="hi")], stream=False)

    response = asyncio.run(consume())
    assert response.message.content == "ok"
    assert response.usage == {}


def test_non_stream_normalizes_unknown_finish_reason():
    import asyncio
    import types

    raw = types.SimpleNamespace(
        choices=[
            types.SimpleNamespace(
                message=types.SimpleNamespace(content="ok", reasoning_content=None, tool_calls=None),
                finish_reason="insufficient_system_resource",
            )
        ],
        model="m",
        usage=types.SimpleNamespace(prompt_tokens=1, completion_tokens=2, total_tokens=3),
    )

    class _FakeCompletions:
        @staticmethod
        async def create(**request):
            return raw

    gateway, _ = _mock_native_gateway([])
    gateway.client.chat.completions = _FakeCompletions()

    async def consume():
        from app.services.agent.native.types import BaseMessage as Message

        return await gateway.generate([Message(role="user", content="hi")], stream=False)

    response = asyncio.run(consume())
    assert response.finish_reason == "stop"


def test_output_token_parameter_switches_request_field_name():
    """output_token_parameter=max_completion_tokens 切换请求字段名。"""
    gateway, _ = _mock_native_gateway([])
    gateway._output_token_parameter = "max_completion_tokens"
    gateway._max_tokens = 4096

    from app.services.agent.native.types import BaseMessage as Message

    request = gateway._build_request([Message(role="user", content="hi")], None, stream=False)
    assert "max_tokens" not in request
    assert request.get("max_completion_tokens") == 4096


def test_system_messages_are_coalesced():
    """多条 system 合并为首条（OpenAI 兼容端硬校验）。"""
    from app.services.agent.native.gateway import normalize_system_messages
    from app.services.agent.native.types import SystemMessage, HumanMessage

    messages = [
        SystemMessage(content="sys-a"),
        SystemMessage(content="sys-b"),
        HumanMessage(content="hi"),
    ]
    result = normalize_system_messages(messages)
    assert len(result) == 2
    assert result[0].role == "system"
    assert "sys-a" in result[0].content and "sys-b" in result[0].content
    assert result[1].role == "user"

# ---------------------------------------------------------------------------
# 认证诊断：401/403 要说清「谁的错、下一步改什么」
# ---------------------------------------------------------------------------


def _bearer_spec(api_key: str, model: str = "auto/GLM-5.3-Flash"):
    from app.services.llm_providers.spec import ProviderSpec

    return ProviderSpec(
        name="draft",
        slug="draft",
        provider_type="openai_compatible",
        base_url="http://127.0.0.1:9/v1",
        model=model,
        api_key=api_key,
    )


def test_key_shape_hint_flags_short_key():
    """把网关名字当 Key 填进去时，必须直接说「太短」，而不是让用户去猜 401。

    实测踩过：provider 里存的是 ``magpie``（6 字符），界面上只显示
    「认证被拒绝：Cookie 可能已失效」，完全指不到真正的原因。
    """
    from app.services.llm_providers import runtime as runtime_module

    hint = runtime_module._key_shape_hint(_bearer_spec("magpie"), cookie=None)
    assert hint is not None
    assert "6 个字符" in hint


def test_key_shape_hint_flags_whitespace_and_bearer_prefix():
    from app.services.llm_providers import runtime as runtime_module

    padded = runtime_module._key_shape_hint(_bearer_spec(" sk-" + "a" * 60 + " "), cookie=None)
    assert padded is not None and "空白" in padded

    prefixed = runtime_module._key_shape_hint(
        _bearer_spec("Bearer sk-" + "a" * 60), cookie=None
    )
    assert prefixed is not None and "Bearer" in prefixed


def test_key_shape_hint_silent_for_wellformed_key():
    from app.services.llm_providers import runtime as runtime_module

    assert runtime_module._key_shape_hint(_bearer_spec("sk-" + "a" * 60), cookie=None) is None
    # Cookie 认证没有 Key 可查，不应误报
    assert runtime_module._key_shape_hint(_bearer_spec("magpie"), cookie="SESSION=x") is None


def test_auth_rejection_distinguishes_401_from_403(monkeypatch):
    """401 与 403 语义不同：前者凭据不被接受，后者只是接口权限。

    旧实现对两者共用一句「Cookie 可能已失效」，把「/models 只给管理员」这种
    正常情况说成了认证失败。
    """
    from app.services.llm_providers import runtime as runtime_module

    spec = _bearer_spec("sk-" + "a" * 60)
    unauthorized = runtime_module._auth_rejection(
        spec, url="http://x/v1/models", started=0.0, status_code=401,
        body='{"error":"invalid api key"}', cookie=None,
    )
    assert unauthorized["ok"] is False
    assert "401" in unauthorized["message"]
    assert "API Key" in unauthorized["message"]
    # 上游原文放 detail，不再拼进 message —— 拼进去会让同一段 JSON 在
    # 摘要、认证、对话复核里重复三遍，把真正有用的提示挤到看不见。
    assert "invalid api key" not in unauthorized["message"]
    assert "invalid api key" in (unauthorized.get("detail") or "")

    forbidden = runtime_module._auth_rejection(
        spec, url="http://x/v1/models", started=0.0, status_code=403,
        body="forbidden", cookie=None,
    )
    assert forbidden["ok"] is False
    assert "403" in forbidden["message"]
    # 403 要明确「Key 已被接受」，避免用户去改一个正确的 Key
    assert "已被接受" in forbidden["message"]


def test_auth_rejection_for_cookie_mentions_login_state():
    from app.services.llm_providers import runtime as runtime_module
    from app.services.llm_providers.spec import ProviderSpec

    spec = ProviderSpec(
        name="ent", slug="ent", provider_type="enterprise_cookie",
        base_url="http://x/v1", model="m", api_key=None,
    )
    result = runtime_module._auth_rejection(
        spec, url="http://x/models", started=0.0, status_code=401,
        body="", cookie="SESSION=stale",
    )
    assert "Cookie" in result["message"]
    assert result.get("auth_kind") == "cookie"


def test_test_provider_falls_back_to_chat_when_models_is_restricted(monkeypatch):
    """``/models`` 被 403 拒、但对话接口通 → 认证应判为有效。

    很多 OpenAI 兼容网关只对管理员开放模型清单。只凭 /models 判「认证失败」
    会让人反复去改一份本来正确的 Key。
    """
    from app.services.llm_providers import runtime as runtime_module

    async def ok_network(spec, transport):
        return {"stage": "network", "ok": True, "elapsed_ms": 1}

    async def forbidden_registry(spec, transport, headers):
        return (
            {"stage": "auth", "ok": False, "elapsed_ms": 1, "status_code": 403,
             "message": "接口拒绝访问（HTTP 403）"},
            [],
        )

    async def ok_chat(spec, transport, headers, *, model, with_tools):
        return {
            "stage": "tools" if with_tools else "chat",
            "ok": True, "elapsed_ms": 1, "status_code": 200, "content": "ok",
        }

    monkeypatch.setattr(runtime_module, "_probe_network", ok_network)
    monkeypatch.setattr(runtime_module, "_probe_registry", forbidden_registry)
    monkeypatch.setattr(runtime_module, "_probe_chat", ok_chat)

    import asyncio

    result = asyncio.run(runtime_module.test_provider(_bearer_spec("sk-" + "a" * 60)))

    assert result["ok"] is True
    # 全部通过时摘要固定是「全部检查通过」，受限差异放在 note 里
    assert "对话接口已验证可用" in (result.get("note") or "")
    # 认证阶段被原地改写成通过，不能留一条「第一个失败阶段」把结论带偏
    auth_stage = next(item for item in result["stages"] if item["stage"] == "auth")
    assert auth_stage["ok"] is True


def test_test_provider_keeps_failure_when_chat_also_rejects(monkeypatch):
    """``/models`` 和对话都被拒 → 仍然是认证失败，且摘要指向认证阶段。"""
    from app.services.llm_providers import runtime as runtime_module

    async def ok_network(spec, transport):
        return {"stage": "network", "ok": True, "elapsed_ms": 1}

    async def forbidden_registry(spec, transport, headers):
        return (
            {"stage": "auth", "ok": False, "elapsed_ms": 1, "status_code": 401,
             "message": "认证被拒绝（HTTP 401）：上游不认这个 API Key"},
            [],
        )

    async def rejected_chat(spec, transport, headers, *, model, with_tools):
        return {
            "stage": "chat", "ok": False, "elapsed_ms": 1, "status_code": 401,
            "message": "unauthorized",
        }

    monkeypatch.setattr(runtime_module, "_probe_network", ok_network)
    monkeypatch.setattr(runtime_module, "_probe_registry", forbidden_registry)
    monkeypatch.setattr(runtime_module, "_probe_chat", rejected_chat)

    import asyncio

    result = asyncio.run(runtime_module.test_provider(_bearer_spec("sk-" + "a" * 60)))

    assert result["ok"] is False
    assert result["stage"] == "auth"


def test_deep_probe_does_not_spend_tokens_twice(monkeypatch):
    """深度检测：认证复核阶段已经发过一条对话，就不再重复发第二次。"""
    from app.services.llm_providers import runtime as runtime_module

    calls = {"chat": 0, "stream": 0, "tools": 0}

    async def ok_network(spec, transport):
        return {"stage": "network", "ok": True, "elapsed_ms": 1}

    async def forbidden_registry(spec, transport, headers):
        return (
            {"stage": "auth", "ok": False, "elapsed_ms": 1, "status_code": 403,
             "message": "forbidden"},
            [],
        )

    async def chat(spec, transport, headers, *, model, with_tools):
        calls["tools" if with_tools else "chat"] += 1
        return {"stage": "tools" if with_tools else "chat", "ok": True, "elapsed_ms": 1}

    async def stream(spec, transport, headers, *, model):
        calls["stream"] += 1
        return {"stage": "stream", "ok": True, "elapsed_ms": 1, "frames": 3}

    monkeypatch.setattr(runtime_module, "_probe_network", ok_network)
    monkeypatch.setattr(runtime_module, "_probe_registry", forbidden_registry)
    monkeypatch.setattr(runtime_module, "_probe_chat", chat)
    monkeypatch.setattr(runtime_module, "_probe_stream", stream)

    import asyncio

    result = asyncio.run(runtime_module.test_provider(_bearer_spec("sk-" + "a" * 60), deep=True))

    assert result["ok"] is True
    assert calls["chat"] == 1, "认证复核已发过对话，深度阶段不该再发一次"
    assert calls["stream"] == 1
    assert calls["tools"] == 1


# ── invalidate_cache 必须连 Agent 缓存一起清空（内网修复回归） ──────────


def test_invalidate_cache_clears_agent_cache(monkeypatch):
    """凭据/配置变更后必须连 Agent 缓存一起清空。

    只失效 provider 解析缓存时，_get_agent 的 TTLCache 仍命中旧 Agent
    （内嵌构建时刻的 Cookie），表现是「登录成功后对话依旧 401」。
    """
    from app.services import agent_service
    from app.services.llm_providers import spec

    calls: list[str] = []

    class _FakeSvc:
        def clear_agent_cache(self):
            calls.append("cleared")

    spec._cache = {"stale": True}  # type: ignore[attr-defined]
    monkeypatch.setattr(agent_service, "get_agent_service", lambda: _FakeSvc())

    spec.invalidate_cache()

    assert calls == ["cleared"], "Agent 缓存必须被清空"
    assert spec._cache is None, "provider 解析缓存必须失效"


def test_invalidate_cache_swallows_agent_cache_errors(monkeypatch):
    """缓存清理失败不得阻断凭据写入路径（调用方在请求线程里）。"""
    from app.services import agent_service
    from app.services.llm_providers import spec

    def _boom():
        raise RuntimeError("boom")

    monkeypatch.setattr(agent_service, "get_agent_service", _boom)
    spec.invalidate_cache()  # 不应抛出


# ── 批量健康探测（8.5.1：延迟/失败率/账号池一屏看完）──────────────────


def test_batch_health_check_endpoint_ok_and_pool_stats(monkeypatch):
    """两个 provider（1 ok / 1 fail）+ cookie 账号池计数 → 聚合返回。"""
    from unittest.mock import AsyncMock

    from fastapi.testclient import TestClient
    from sqlalchemy import delete

    from app.db.models import LlmProviderModel, LlmProviderCredentialModel, UserModel
    from app.db.session import create_db_session
    from app.main import app
    from app.services.llm_providers import runtime
    from app.core.security import create_access_token

    from uuid import uuid4

    suffix = uuid4().hex[:8]
    with create_db_session() as db:
        admin = UserModel(
            email=f"hc-admin-{suffix}@test.local",
            name="hc-admin",
            password_hash="test-only",
            role="admin",
        )
        db.add(admin)
        db.flush()
        p_ok = LlmProviderModel(
            name=f"ok-{suffix}", slug=f"ok-{suffix}", provider_type="openai_compatible",
            base_url="https://ok.example.com", model="gpt-test", enabled=True,
        )
        p_fail = LlmProviderModel(
            name=f"fail-{suffix}", slug=f"fail-{suffix}", provider_type="openai_compatible",
            base_url="https://fail.example.com", model="gpt-test", enabled=True,
        )
        db.add_all([p_ok, p_fail])
        db.flush()
        db.add(LlmProviderCredentialModel(
            provider_id=p_ok.id, status="active", cookie_encrypted="c", label="a",
        ))
        db.add(LlmProviderCredentialModel(
            provider_id=p_ok.id, status="expired", cookie_encrypted="c2", label="b",
        ))
        db.commit()
        ok_id, fail_id, admin_id = p_ok.id, p_fail.id, admin.id

    async def _fake_probe(spec, *, deep=False):
        if "ok.example.com" in spec.base_url:
            return {"ok": True, "stage": "models", "message": "", "stages": [],
                    "elapsed_ms": 42, "models": [{"id": "gpt-test"}]}
        return {"ok": False, "stage": "network", "message": "connection refused",
                "stages": [], "elapsed_ms": 10, "models": []}

    monkeypatch.setattr(runtime, "test_provider", AsyncMock(side_effect=_fake_probe))

    try:
        client = TestClient(app)
        from app.core.config import get_settings

        settings = get_settings()
        token = create_access_token(
            {"sub": str(admin_id)},
            secret=settings.auth_secret_key,
            expires_in_seconds=settings.auth_token_expire_minutes * 60,
        )
        resp = client.post(
            "/api/v1/settings/llm-providers/health-check",
            json=[ok_id, fail_id],
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["total"] == 2 and body["ok"] == 1 and body["failed"] == 1
        by_id = {p["provider_id"]: p for p in body["providers"]}
        assert by_id[ok_id]["ok"] is True
        assert by_id[ok_id]["models_count"] == 1
        assert by_id[ok_id]["account_pool"] == {"active": 1, "expired": 1, "failed": 0}
        assert by_id[fail_id]["ok"] is False
        assert "connection refused" in by_id[fail_id]["message"]
    finally:
        # 先删子表再删父表：llm_provider_chat_models / _credentials 的 provider_id
        # 外键都没有 ondelete，PG/MySQL 会 ForeignKeyViolation（SQLite 不校验）。
        with create_db_session() as db:
            from app.db.models import LlmModelCatalogModel

            db.execute(delete(LlmModelCatalogModel).where(
                LlmModelCatalogModel.provider_id.in_([ok_id, fail_id])))
            db.execute(delete(LlmProviderCredentialModel).where(
                LlmProviderCredentialModel.provider_id.in_([ok_id, fail_id])))
            db.execute(delete(LlmProviderModel).where(LlmProviderModel.id.in_([ok_id, fail_id])))
            db.execute(delete(UserModel).where(UserModel.id == admin_id))
            db.commit()


def test_model_discovery_replaces_stale_primary_model(monkeypatch):
    """同步对齐上游后，被下架的主模型必须自动切换，否则对话一直 404。

    旧实现只清 roles 绑定、不清 row.model：同步后界面仍显示旧名字，
    用户完全不知道「为什么突然模型不存在」。现在后端会切到目录里的第一个
    文本模型，并在返回值里带上旧名字供前端提示。
    """
    from app.services.llm_providers import discovery

    created = client.post(
        "/api/v1/settings/llm-providers",
        json={
            "name": "stale-primary",
            "slug": "stale-primary",
            "provider_type": "openai_compatible",
            "base_url": "https://gw.example.com",
            "model": "retired-model",
            "api_key": "k",
        },
        headers=_auth_headers(),
    )
    assert created.status_code == 201, created.text
    provider_id = created.json()["id"]

    # 先播种「上游还认 retired-model 时」的目录 —— 只有目录里存在过这个名字，
    # 下一次同步才会把它算进 disappearing（下架）集合。
    from app.services.llm_providers import catalog

    with create_db_session() as db:
        catalog.upsert_models(
            db, provider_id,
            [{"model_key": "retired", "model_name": "retired-model",
              "task_type": "text-generation"}],
        )
        db.commit()

    async def fake_fetch(**kwargs):
        return (
            [
                {"model_key": "new-text", "model_name": "New-Text-Model",
                 "task_type": "text-generation", "max_tokens": 8192, "extra": {}},
                {"model_key": "new-image", "model_name": "New-Image-Model",
                 "task_type": "text-to-image", "max_tokens": None, "extra": {}},
            ],
            {"ok": True},
        )

    monkeypatch.setattr(discovery, "fetch_models", fake_fetch)
    resp = client.post(
        f"/api/v1/settings/llm-providers/{provider_id}/models/discover",
        headers=_auth_headers(),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["primary_replaced"] == "retired-model", body

    with create_db_session() as db:
        row = db.get(LlmProviderModel, provider_id)
        # 应跳过 text-to-image，选中第一个 text-generation
        assert row.model == "New-Text-Model", row.model
