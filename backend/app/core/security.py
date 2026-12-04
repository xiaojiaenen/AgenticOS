"""安全原语：JWT 签发/校验、密码哈希、凭据加密。

## 自研归位（docs/design/系统改造总方案.md 战线 B）

- **JWT**：原先手写 base64+HMAC，未校验 header.alg（alg 混淆攻击面）、无
  标准校验链。现改用 **PyJWT**（BSD，标准实现），固定 ``algorithms=["HS256"]``
  白名单 —— 伪造 ``none``/``RS256`` header 的令牌直接拒绝。签名/载荷格式
  与旧实现兼容（同为 HS256 紧凑序列化），存量令牌在升级后仍然有效。
- **密码哈希**：PBKDF2-SHA256(200k) → **Argon2id**（OWASP 2025 首选，
  argon2-cffi MIT 零 CVE）。存量 pbkdf2 哈希走「双验过渡」：``verify_password``
  按哈希前缀分派，登录成功后由 ``needs_rehash`` 提示服务层无缝升级为 argon2。
  passlib 已停维护，不引入。
- **凭据加密**：Fernet（cryptography）不变 —— 这本来就是标准库用法。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
from typing import Any

import jwt as pyjwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.fernet import Fernet

# ── 凭据加密（Fernet）──────────────────────────────────────────────────


def _derive_fernet_key(secret: str) -> bytes:
    """从 AUTH_SECRET_KEY 派生 Fernet 对称加密密钥。"""
    return base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest())


def encrypt_credential(plaintext: str, *, secret: str) -> str:
    """加密凭据（如邮箱密码），返回 Fernet 密文。"""
    f = Fernet(_derive_fernet_key(secret))
    return f.encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_credential(ciphertext: str, *, secret: str) -> str:
    """解密凭据，返回明文。"""
    f = Fernet(_derive_fernet_key(secret))
    return f.decrypt(ciphertext.encode("ascii")).decode("utf-8")


# ── 密码哈希：Argon2id 主方案 + PBKDF2 存量双验 ────────────────────────

#: OWASP 2025 推荐参数（argon2-cffi 默认值即 v19 参数集，显式写出便于审计）
_ARGON2_HASHER = PasswordHasher()

#: 存量哈希前缀（迁移前 hash_password 的产物）
LEGACY_PBKDF2_PREFIX = "pbkdf2_sha256$"


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def _verify_pbkdf2(password: str, password_hash: str) -> bool:
    """存量 PBKDF2 哈希校验（只读，不再产生新哈希）。"""
    try:
        scheme, iterations, salt_raw, digest_raw = password_hash.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        salt = _b64decode(salt_raw)
        expected = _b64decode(digest_raw)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(iterations))
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def is_legacy_hash(password_hash: str | None) -> bool:
    """是否存量 PBKDF2 哈希（尚未升级到 argon2）。"""
    return isinstance(password_hash, str) and password_hash.startswith(LEGACY_PBKDF2_PREFIX)


def hash_password(password: str) -> str:
    """Argon2id 哈希。新用户/改密一律走这里。"""
    return _ARGON2_HASHER.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """双验入口：按哈希格式分派到 argon2 或存量 pbkdf2。

    登录链路在成功后配合 :func:`needs_rehash` 无缝升级存量哈希，
    用户无感知，也不需要任何「改密码才升级」的运营动作。
    """
    if not isinstance(password_hash, str) or not password_hash:
        return False
    if is_legacy_hash(password_hash):
        return _verify_pbkdf2(password, password_hash)
    try:
        return _ARGON2_HASHER.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str | None) -> bool:
    """该哈希是否应升级：存量 pbkdf2 → True；argon2 参数过时 → True。

    供登录成功路径调用（见 auth_service.login），失败登录不应升级。
    """
    if not isinstance(password_hash, str) or not password_hash:
        return False
    if is_legacy_hash(password_hash):
        return True
    try:
        return _ARGON2_HASHER.check_needs_rehash(password_hash)
    except (InvalidHashError, ValueError):
        return False


# ── JWT（PyJWT，算法白名单）───────────────────────────────────────────

#: 算法白名单：decode 显式传入，伪造 header.alg=none / RS256 的令牌直接拒绝
_JWT_ALGORITHMS = ["HS256"]

#: 令牌受众（`aud`）：本平台签发的全部令牌。
#: 引入 `aud` 的意义（§8.6）：如果同一密钥也被别的服务使用（或未来拆出），
#: `aud` 能把「发给本平台的令牌」与「发给别处的令牌」区分开 ——
#: 只靠 `scope` claim 是应用层约定，`aud` 是标准声明，库级校验。
JWT_AUDIENCE = "agenticos"

#: 令牌类型（`typ`）：**必须**在签发时显式声明，解析时校验。
#:
#: 为什么需要（§8.6）：平台 JWT、公开会话、网站预览、私有部署、外部系统
#: 五类令牌此前全部用同一个 `auth_secret_key` + 同一个 `sub` 字段，
#: 只靠「有没有某个 claim」区分 —— 一张预览令牌如果被拿去当登录令牌用，
#: 校验方只能靠"没有 sid/role"这类间接特征拒绝，一旦某个 claim 语义重叠
#: 就是越权。`typ` 让「令牌用途」变成一等公民。
TOKEN_TYP_PLATFORM = "platform"          # 登录会话（sub=user_id, sid）
TOKEN_TYP_WEBSITE_PREVIEW = "website_preview"    # 预览访问
TOKEN_TYP_WEBSITE_PRIVATE = "website_private"    # 私有部署访问
TOKEN_TYP_PUBLIC_SESSION = "public_session"      # 公开智能体匿名会话
TOKEN_TYP_EXTERNAL_SYSTEM = "external_system"    # 外部系统集成
TOKEN_TYP_APP_USER = "app_user"                  # 应用平台用户令牌（app_id + user_id）

#: 允许的令牌类型全集（校验时用）。
KNOWN_TOKEN_TYPS: frozenset[str] = frozenset(
    {
        TOKEN_TYP_PLATFORM,
        TOKEN_TYP_WEBSITE_PREVIEW,
        TOKEN_TYP_WEBSITE_PRIVATE,
        TOKEN_TYP_PUBLIC_SESSION,
        TOKEN_TYP_EXTERNAL_SYSTEM,
        TOKEN_TYP_APP_USER,
    }
)


def create_access_token(
    payload: dict[str, Any],
    *,
    secret: str,
    expires_in_seconds: int,
    token_typ: str | None = None,
    audience: str | None = JWT_AUDIENCE,
) -> str:
    """签发 HS256 JWT（与旧手写实现的线上格式兼容，存量令牌不失效）。

    ``token_typ`` 会写入 ``typ`` claim；``audience`` 会写入 ``aud``。
    两者都可省略 —— **省略是为了兼容存量调用方与存量令牌**：
    已有部署签出的令牌没有 `typ`/`aud`，解析端必须继续接受（见
    `decode_access_token` 的 `expected_typ` 语义）。
    """
    now = int(time.time())
    body = {
        **payload,
        "iat": now,
        "exp": now + expires_in_seconds,
    }
    if token_typ:
        body["typ"] = token_typ
    if audience:
        body["aud"] = audience
    return pyjwt.encode(body, secret, algorithm="HS256")


def decode_access_token(
    token: str,
    *,
    secret: str,
    expected_typ: str | None = None,
    audience: str | None = JWT_AUDIENCE,
) -> dict[str, Any] | None:
    """校验并解码 JWT；任何失败（签名/过期/算法不符/格式坏）返回 None。

    与旧实现语义对齐：``exp`` 必填且必须未过期；返回的 payload 含 iat/exp。

    ``expected_typ``：要求令牌的 ``typ`` claim 等于该值。
    **但 `typ` 缺失时放行**（返回 payload）—— 存量令牌是在引入 `typ` 之前
    签发的，一律拒绝会让所有在线用户掉线。这是有意的过渡策略：
    新令牌都带 `typ`，旧令牌随过期自然淘汰。

    ``audience``：校验 ``aud``。同样对缺失放行（同上理由）。
    传 ``None`` 表示不校验受众。
    """
    try:
        payload = pyjwt.decode(
            token,
            secret,
            algorithms=_JWT_ALGORITHMS,
            # `verify_aud: False` 关闭 PyJWT 的自动 aud 校验（它在 aud 缺失时
            # 会直接抛 InvalidAudienceError），改由下面手动判断 ——
            # 这样才能实现「缺失放行、有值则必须匹配」的过渡语义。
            options={"require": ["exp"], "verify_aud": False},
        )
    except pyjwt.PyJWTError:
        return None

    # 受众校验：有 `aud` 就必须匹配；缺失放行（存量令牌）
    if audience is not None:
        aud = payload.get("aud")
        if aud is not None:
            # aud 可能是字符串或字符串数组（RFC 7519 两种都允许）
            aud_values = aud if isinstance(aud, list) else [aud]
            if audience not in aud_values:
                return None

    # 类型校验：有 `typ` 就必须匹配；缺失放行（存量令牌）
    if expected_typ is not None:
        typ = payload.get("typ")
        if typ is not None and typ != expected_typ:
            return None

    return payload
