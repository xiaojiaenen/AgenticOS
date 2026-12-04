"""回归：令牌必须带 `typ` / `aud` 声明，且不可跨用途混用（§8.6）。

背景：平台 JWT、公开会话、网站预览、私有部署、应用平台用户令牌
**全部用同一个 `auth_secret_key`**，只靠「有没有某个 claim」区分用途
（`scope` / `app_id` / `slug`）。一张预览令牌如果被拿去当登录令牌用，
校验方只能靠"没有 sid/role"这类间接特征拒绝 —— 一旦某个 claim 语义重叠
就是越权。

修法：
1. `create_access_token` 支持 `token_typ` / `audience` 参数
2. `decode_access_token` 支持 `expected_typ`，有 `typ` 就必须匹配
3. **缺失 `typ` 的存量令牌放行**（否则升级瞬间所有在线用户掉线）
"""
from __future__ import annotations

from app.core.security import (
    JWT_AUDIENCE,
    KNOWN_TOKEN_TYPS,
    TOKEN_TYP_APP_USER,
    TOKEN_TYP_PLATFORM,
    TOKEN_TYP_PUBLIC_SESSION,
    TOKEN_TYP_WEBSITE_PREVIEW,
    TOKEN_TYP_WEBSITE_PRIVATE,
    create_access_token,
    decode_access_token,
)

SECRET = "x" * 40  # 32 字节以上，避免 PyJWT 的弱密钥告警


def _make(typ: str | None, **extra) -> str:
    payload = {"sub": "1", **extra}
    return create_access_token(
        payload,
        secret=SECRET,
        expires_in_seconds=60,
        token_typ=typ,
        audience=JWT_AUDIENCE if typ else None,
    )


class TestTokenTypeDeclaration:
    def test_typ_written_into_token(self):
        token = _make(TOKEN_TYP_PLATFORM)
        payload = decode_access_token(token, secret=SECRET)
        assert payload is not None
        assert payload["typ"] == TOKEN_TYP_PLATFORM

    def test_aud_written_into_token(self):
        token = _make(TOKEN_TYP_PLATFORM)
        payload = decode_access_token(token, secret=SECRET)
        assert payload["aud"] == JWT_AUDIENCE

    def test_all_five_typs_are_known(self):
        """五种在用的令牌类型都必须在已知集合里。

        `KNOWN_TOKEN_TYPS` 实际有 6 个：多出的 `external_system` 是为
        外部系统集成预留的（当前还没签发点，但校验端已能识别）。
        """
        for typ in (
            TOKEN_TYP_PLATFORM,
            TOKEN_TYP_WEBSITE_PREVIEW,
            TOKEN_TYP_WEBSITE_PRIVATE,
            TOKEN_TYP_PUBLIC_SESSION,
            TOKEN_TYP_APP_USER,
        ):
            assert typ in KNOWN_TOKEN_TYPS
        assert len(KNOWN_TOKEN_TYPS) == 6


class TestCrossTypeRejection:
    """核心安全属性：令牌不能跨用途使用。"""

    def test_preview_token_rejected_as_platform(self):
        token = _make(TOKEN_TYP_WEBSITE_PREVIEW, scope="website_preview")
        assert (
            decode_access_token(token, secret=SECRET, expected_typ=TOKEN_TYP_PLATFORM)
            is None
        )

    def test_app_token_rejected_as_platform(self):
        token = _make(TOKEN_TYP_APP_USER, app_id="a", user_id=1)
        assert (
            decode_access_token(token, secret=SECRET, expected_typ=TOKEN_TYP_PLATFORM)
            is None
        )

    def test_platform_token_rejected_as_preview(self):
        token = _make(TOKEN_TYP_PLATFORM, sid="s1")
        assert (
            decode_access_token(
                token, secret=SECRET, expected_typ=TOKEN_TYP_WEBSITE_PREVIEW
            )
            is None
        )

    def test_private_token_rejected_as_preview(self):
        a = _make(TOKEN_TYP_WEBSITE_PRIVATE)
        assert (
            decode_access_token(
                a, secret=SECRET, expected_typ=TOKEN_TYP_WEBSITE_PREVIEW
            )
            is None
        )

    def test_correct_type_accepted(self):
        for typ in KNOWN_TOKEN_TYPS:
            token = _make(typ)
            assert (
                decode_access_token(token, secret=SECRET, expected_typ=typ) is not None
            ), f"{typ} 按自身类型校验失败"


class TestLegacyTokenCompatibility:
    """存量令牌（引入 typ 之前签发的）必须继续可用。"""

    def test_legacy_token_without_typ_accepted(self):
        legacy = create_access_token(
            {"sub": "1"}, secret=SECRET, expires_in_seconds=60, audience=None
        )
        payload = decode_access_token(
            legacy, secret=SECRET, expected_typ=TOKEN_TYP_PLATFORM
        )
        assert payload is not None, "存量令牌被拒绝了 —— 升级会让所有用户掉线"
        assert "typ" not in payload

    def test_legacy_token_without_aud_accepted(self):
        legacy = create_access_token(
            {"sub": "1"}, secret=SECRET, expires_in_seconds=60, audience=None
        )
        assert decode_access_token(legacy, secret=SECRET) is not None

    def test_no_expected_typ_accepts_any(self):
        """不传 expected_typ 时不校验类型（公开会话那条路径的用法）。"""
        for typ in KNOWN_TOKEN_TYPS:
            token = _make(typ)
            assert decode_access_token(token, secret=SECRET) is not None


class TestAudienceValidation:
    def test_wrong_audience_rejected(self):
        token = create_access_token(
            {"sub": "1"},
            secret=SECRET,
            expires_in_seconds=60,
            token_typ=TOKEN_TYP_PLATFORM,
            audience="other-service",
        )
        assert decode_access_token(token, secret=SECRET, audience=JWT_AUDIENCE) is None

    def test_audience_none_skips_check(self):
        token = create_access_token(
            {"sub": "1"},
            secret=SECRET,
            expires_in_seconds=60,
            token_typ=TOKEN_TYP_PLATFORM,
            audience="other-service",
        )
        assert decode_access_token(token, secret=SECRET, audience=None) is not None

    def test_audience_array_form(self):
        """`aud` 允许是数组（RFC 7519）。"""
        import jwt as pyjwt

        token = pyjwt.encode(
            {
                "sub": "1",
                "aud": ["other", JWT_AUDIENCE],
                "exp": 9999999999,
                "typ": TOKEN_TYP_PLATFORM,
            },
            SECRET,
            algorithm="HS256",
        )
        assert decode_access_token(token, secret=SECRET) is not None


class TestSignatureStillRequired:
    def test_wrong_secret_rejected(self):
        token = _make(TOKEN_TYP_PLATFORM)
        assert decode_access_token(token, secret="y" * 40) is None

    def test_expired_rejected(self):
        token = create_access_token(
            {"sub": "1"},
            secret=SECRET,
            expires_in_seconds=-10,
            token_typ=TOKEN_TYP_PLATFORM,
        )
        assert decode_access_token(token, secret=SECRET) is None


class TestIssuanceSitesDeclareTyp:
    """源码级：所有签发点都必须声明 token_typ（不能有新漏的）。"""

    def test_all_create_calls_pass_token_typ(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[1] / "app"
        offenders = []
        for py in root.rglob("*.py"):
            text = py.read_text(encoding="utf-8", errors="replace")
            if "create_access_token(" not in text:
                continue
            # 定义处不算
            if py.name == "security.py":
                continue
            # 按调用切块检查
            idx = 0
            while True:
                idx = text.find("create_access_token(", idx)
                if idx == -1:
                    break
                block = text[idx : idx + 400]
                if "token_typ" not in block:
                    line = text[:idx].count("\n") + 1
                    offenders.append(f"{py.relative_to(root)}:{line}")
                idx += 1
        assert offenders == [], f"签发点未声明 token_typ：{offenders}"
