"""Desktop model sync + OpenAI-compatible direct LLM pass-through.

The desktop agent runs its own ADK-Rust loop on the user's machine. When it needs
a completion it calls ``POST /desktop/chat/completions`` with the user's JWT.

Why a dedicated endpoint instead of ``/v1/chat/completions``
-----------------------------------------------------------
``/v1/chat/completions`` is the *agent* gateway: it runs the server-side
AgenticOS agent (cloud tools, PPT pipeline, server sessions) and requires an
``sk-agenticos-*`` API key. Desktop must run the *local* agent and must not be
forced to acquire a separate API key.

This endpoint therefore speaks the same OpenAI wire format (including streaming
``tool_calls`` deltas that ADK-Rust needs) but goes through the server's single
LLM authority: ``build_gateway_for_active_provider``. That means the desktop
client gets the exact primary model configured in the admin console, plus the
full Cookie account pool, TLS/provider transport settings, daily quota and usage
accounting. The ``model`` field sent by the client is **always ignored** and
overwritten with the server's primary chat model.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.data_path import set_current_user_id
from app.db.models import UserModel
from app.services.llm_providers.runtime import (
    ProviderUnavailable,
    SharedPoolEmpty,
    build_gateway_for_active_provider,
)
from app.services.llm_providers.spec import resolve_active_provider, resolve_model_for_role
from app.services.quota_service import DailyQuotaExceeded, check_daily_quota
from app.services.usage_recorder import record_direct_usage

logger = logging.getLogger("agenticos.desktop_model")
router = APIRouter(prefix="/desktop", tags=["desktop-control"])

# Only OpenAI-standard completion fields are forwarded. Provider-level defaults
# (extra_body, sampling, token parameter) are merged from the server config.
_FORWARD_FIELDS = frozenset({
    "messages", "tools", "tool_choice", "stream", "temperature", "top_p",
    "max_tokens", "max_completion_tokens", "stop", "n", "presence_penalty",
    "frequency_penalty", "seed", "response_format", "parallel_tool_calls",
    "reasoning_effort",
})


def server_chat_model() -> dict[str, Any]:
    """Resolve the single primary chat model configured on the server."""
    from app.services.llm_providers.spec import ENV_PROVIDER_SLUG

    try:
        spec = resolve_active_provider()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"无法读取服务端主模型配置：{exc}") from exc

    model = (resolve_model_for_role(spec, "chat") or get_settings().openai_model or "").strip()
    if not model:
        raise HTTPException(
            status_code=503,
            detail="服务端未配置主模型，请在管理后台 → AI 提供商中设置默认模型",
        )
    return {
        "model": model,
        "provider": spec.name,
        "provider_slug": spec.slug,
        "source": "env" if spec.slug == ENV_PROVIDER_SLUG else spec.source,
    }


@router.get("/model")
def get_model(current_user: UserModel = Depends(get_current_user)) -> dict[str, Any]:
    """Primary model the desktop client must display and use."""
    return server_chat_model()


def _error(status: int, message: str, err_type: str = "api_error") -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"message": message, "type": err_type}},
    )


def _build_request(body: dict[str, Any], gateway: Any, model: str) -> dict[str, Any]:
    request: dict[str, Any] = {
        key: value for key, value in body.items()
        if key in _FORWARD_FIELDS and value is not None
    }
    if not isinstance(request.get("messages"), list) or not request["messages"]:
        raise HTTPException(status_code=400, detail="messages 不能为空")

    # The server is the sole authority for the model name.
    request["model"] = model

    # Provider-level defaults win unless the client explicitly overrides a
    # sampling parameter; extra_body carries provider-required fields.
    for key, value in (getattr(gateway, "_sampling", None) or {}).items():
        request.setdefault(key, value)
    extra_body = dict(getattr(gateway, "_extra_body", None) or {})
    if extra_body:
        request["extra_body"] = extra_body

    token_param = getattr(gateway, "_output_token_parameter", None) or "max_tokens"
    if token_param == "max_completion_tokens" and "max_tokens" in request:
        request["max_completion_tokens"] = request.pop("max_tokens")

    if request.get("stream"):
        # Usage frames are needed for quota accounting.
        request.setdefault("stream_options", {"include_usage": True})
    return request


def _usage(raw: Any) -> dict[str, int]:
    from app.services.llm_providers import direct

    return direct.extract_usage(raw)


@router.post("/chat/completions")
async def chat_completions(
    request: Request,
    current_user: UserModel = Depends(get_current_user),
):
    """OpenAI-compatible completion using the server's primary chat model."""
    set_current_user_id(current_user.id)

    try:
        check_daily_quota(current_user.id, role=current_user.role)
    except DailyQuotaExceeded as exc:
        return _error(429, str(exc), "rate_limit_error")

    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _error(400, "Invalid JSON body", "invalid_request_error")
    if not isinstance(body, dict):
        return _error(400, "Invalid JSON body", "invalid_request_error")

    info = server_chat_model()
    model = info["model"]
    settings = get_settings()
    started = time.monotonic()

    try:
        gateway = build_gateway_for_active_provider(
            max_tokens=settings.agent_max_tokens,
            timeout=settings.llm_timeout,
            model=model,
        )
        payload = _build_request(body, gateway, gateway.model_name or model)
        model = payload["model"]
        client = gateway.client
    except SharedPoolEmpty as exc:
        return _error(503, str(exc))
    except ProviderUnavailable as exc:
        return _error(502, str(exc))
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("desktop model gateway build failed", exc_info=True)
        return _error(502, f"上游模型网关不可用：{exc}")

    if not payload.get("stream"):
        try:
            raw = await client.chat.completions.create(**payload)
        except Exception as exc:  # noqa: BLE001
            logger.warning("desktop model completion failed", exc_info=True)
            return _error(502, f"上游模型调用失败：{exc}")

        from app.services.llm_providers import direct

        result = raw.model_dump(exclude_none=True) if hasattr(raw, "model_dump") else dict(raw)
        result["model"] = model
        await record_direct_usage(
            user_id=current_user.id,
            gateway=gateway,
            usage=_usage(raw),
            model_name=model,
            latency_ms=int((time.monotonic() - started) * 1000),
            output_text=direct.extract_text(raw),
            tool_calls=len(direct.extract_tool_calls(raw)),
        )
        return JSONResponse(status_code=200, content=result)

    async def event_stream():
        from app.services.llm_providers import direct

        text_parts: list[str] = []
        tool_count = 0
        final_usage: dict[str, int] = {}
        try:
            stream = await client.chat.completions.create(**payload)
            async for chunk in stream:
                obj = (
                    chunk.model_dump(exclude_none=True)
                    if hasattr(chunk, "model_dump")
                    else chunk
                )
                if not isinstance(obj, dict):
                    continue
                obj["model"] = model
                if isinstance(obj.get("usage"), dict):
                    final_usage = _usage(chunk)
                for choice in obj.get("choices") or []:
                    delta = choice.get("delta") or {}
                    if delta.get("content"):
                        text_parts.append(str(delta["content"]))
                    if delta.get("tool_calls"):
                        tool_count += len(delta["tool_calls"])
                yield f"data: {json.dumps(obj, ensure_ascii=False, default=str)}\n\n".encode()
        except Exception as exc:  # noqa: BLE001
            logger.warning("desktop model stream failed", exc_info=True)
            yield (
                "data: "
                + json.dumps(
                    {
                        "id": "chatcmpl-desktop-error",
                        "object": "chat.completion.chunk",
                        "model": model,
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "error"}],
                        "error": {"message": str(exc)},
                    },
                    ensure_ascii=False,
                )
                + "\n\n"
            ).encode()
        finally:
            await record_direct_usage(
                user_id=current_user.id,
                gateway=gateway,
                usage=final_usage,
                model_name=model,
                latency_ms=int((time.monotonic() - started) * 1000),
                output_text="".join(text_parts),
                tool_calls=tool_count,
            )
        yield b"data: [DONE]\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
