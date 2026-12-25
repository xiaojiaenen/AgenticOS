"""Browser-based sign-in handoff for the desktop client (RFC 8252 style).

Flow:
1. Desktop client opens a loopback HTTP listener on 127.0.0.1:<random_port> and
   launches the web ``/desktop/authorize?redirect_uri=...&state=...`` page.
2. After the user signs in on the web (or reuses an existing web session), the
   page calls ``POST /desktop/auth/code`` with its normal session JWT to mint a
   single-use, short-lived authorization code.
3. The browser is redirected to ``http://127.0.0.1:<port>/callback?code=...&state=...``
   so the raw JWT never appears in URLs or browser history.
4. The desktop client exchanges the code at ``POST /desktop/auth/exchange`` for a
   regular platform AuthResponse (with its own AuthSession sid, so revocation and
   sliding renewal behave exactly like normal logins).
"""

from __future__ import annotations

import logging
import secrets
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db
from app.core.config import Settings, get_settings
from app.core.redis import get_redis
from app.db.models import UserModel
from app.services import audit_service
from app.services.auth_service import AuthService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/desktop/auth", tags=["desktop-auth"])

CODE_TTL_SECONDS = 120
_CODE_PREFIX = "desktop:auth_code:"

# Process-local fallback if Redis has not been initialised (unit tests / tooling).
_local_codes: dict[str, tuple[int, float]] = {}


class ExchangeCodeRequest(BaseModel):
    code: str = Field(..., min_length=16, max_length=256)


async def _store_code(code: str, user_id: int) -> None:
    redis = get_redis()
    if redis is not None:
        try:
            await redis.set(f"{_CODE_PREFIX}{code}", str(user_id), ex=CODE_TTL_SECONDS)
            return
        except Exception:  # noqa: BLE001 -- fall back to process-local store
            logger.warning("redis unavailable for desktop auth code; using local store", exc_info=True)
    _local_codes[code] = (user_id, time.monotonic() + CODE_TTL_SECONDS)


async def _consume_code(code: str) -> int | None:
    redis = get_redis()
    if redis is not None:
        try:
            raw = await redis.getdel(f"{_CODE_PREFIX}{code}")
            if raw is not None:
                raw_str = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                return int(raw_str)
            # Fall through to local store in case it was written there.
        except Exception:  # noqa: BLE001
            logger.warning("redis unavailable when consuming desktop code", exc_info=True)
    entry = _local_codes.pop(code, None)
    if entry is None:
        return None
    user_id, expires_at = entry
    if time.monotonic() > expires_at:
        return None
    return user_id


@router.post("/code")
async def mint_code(
    http_request: Request,
    db: Session = Depends(get_db),
    user: UserModel = Depends(get_current_user),
) -> dict[str, Any]:
    """Mint a one-time code for an already-authenticated web session."""
    code = secrets.token_urlsafe(32)
    await _store_code(code, user.id)
    ctx = audit_service.request_context(http_request)
    audit_service.record(
        db, action="auth.desktop_code_issue", actor=user, result="allow",
        resource_type="user", resource_id=user.id,
        ip=ctx["ip"], user_agent=ctx["user_agent"],
        detail={"expires_in": CODE_TTL_SECONDS},
    )
    return {"code": code, "expires_in": CODE_TTL_SECONDS}


@router.post("/exchange")
async def exchange_code(
    payload: ExchangeCodeRequest,
    http_request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Atomically redeem a one-time authorization code for a session token."""
    user_id = await _consume_code(payload.code)
    ctx = audit_service.request_context(http_request)
    if user_id is None:
        audit_service.record(
            db, action="auth.desktop_login", result="deny",
            ip=ctx["ip"], user_agent=ctx["user_agent"],
            detail={"reason": "invalid_or_expired_code"},
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="授权码无效或已过期，请回到客户端重新登录",
        )
    user = db.get(UserModel, user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="账号不存在或已禁用")

    result = AuthService(db, settings)._auth_response(user)
    audit_service.record(
        db, action="auth.desktop_login", actor=user, result="allow",
        resource_type="user", resource_id=user.id,
        ip=ctx["ip"], user_agent=ctx["user_agent"],
        detail={"source": "browser_handoff"},
    )
    return result
