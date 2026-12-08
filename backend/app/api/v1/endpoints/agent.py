import asyncio
import json
import logging
import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse, Response
from sqlalchemy.orm import Session

from app.core.roles import is_admin_like
from app.api.deps import get_current_user, get_db, require_perm
from app.core.config import get_settings
from app.db.models import AgentSessionModel, UserModel
from app.schemas.agent import AgentStreamRequest, ApprovalDecisionRequest, PptExportRequest
from app.services.agent_service import AgentService, get_agent_service
from app.services.rate_limiter import check_window_quota
from app.services.llm_providers.capabilities import supports_vision
from app.services.llm_providers.spec import resolve_active_provider, resolve_model_for_role

router = APIRouter(prefix="/agent", tags=["智能体"])

# 表格版本目录名：u{user}_s{session}_v{n}。save 接口拿它拼路径，必须严格校验，
# 否则 ../ 可以写到 data/sheets 之外。
_SHEET_DIR_RE = re.compile(r"^u\d+_s[\w-]+_v\d+$")

# 表格 / 文档共用的版本目录名校验（u{user}_s{session}_v{n}）。save 接口拿它拼
# 路径，必须严格校验，否则 ../ 可以写到 data 之外。
_VERSION_DIR_RE = _SHEET_DIR_RE

_logger = logging.getLogger("agent.stream")


def _json_default(obj: Any) -> Any:
    """SSE 负载兜底序列化：wuwei 3.2+ 的事件里可能携带 ActionLog 等 dataclass 对象。"""
    import dataclasses

    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    return str(obj)


def _format_sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=_json_default)}\n\n"


# SVG 安全净化：按标签/属性白名单移除危险内容，避免拼接进 HTML 后产生存储型 XSS。
_RE_SCRIPT_BLOCK = re.compile(r"<script\b[^>]*>.*?</script\s*>", re.IGNORECASE | re.DOTALL)
_RE_SELF_CLOSING_SCRIPT = re.compile(r"<script\b[^>]*/\s*>", re.IGNORECASE)
_RE_EVENT_ATTR = re.compile(r'\s+on[a-zA-Z]+\s*=\s*(?:"[^"]*"|\'[^\']*\'|[^\s>]+)', re.IGNORECASE)
_RE_JS_URL = re.compile(r"(?:javascript|vbscript)\s*:|data\s*:\s*text/html", re.IGNORECASE)
_RE_FOREIGN_OBJECT = re.compile(r"<foreignObject\b[^>]*>.*?</foreignObject\s*>", re.IGNORECASE | re.DOTALL)
_RE_SELF_CLOSING_FOREIGN_OBJECT = re.compile(r"<foreignObject\b[^>]*/\s*>", re.IGNORECASE)

# 步骤上限：上游原文 → 面向用户的可操作说法。
# 原文同时是 ThinkingHistoryCompatibilityMiddleware 的匹配键，只在展示层替换。
_MAX_STEPS_RAW_MESSAGE = "任务未完成，已达到最大步骤限制。"
_MAX_STEPS_USER_MESSAGE = (
    "已达到本轮的步骤上限，执行在这里中断了。\n\n"
    "之前每一步的工具调用结果都还在上下文里 —— 直接发「继续」我就能从断点接着做。"
    "如果这个任务经常超限，可以在「智能体配置」里调高该智能体的「最大步骤数」。"
)


# 预览 SVG 的元素 / 属性白名单（fail-closed）。
# 旧正则净化可被实体编码（javascript&#58;）、`<script x=">">`、
# `<use xlink:href=javascript:...>` 绕过；这里用 lxml 解析后逐元素清洗，
# 未知元素/属性一律移除。只作用于「展示层」预览，不改动落盘原始 SVG。
# 实现已抽到 app/services/svg_sanitize.py（缩略图端点等也需要同一份白名单，
# 此前只有这里净化、其他路径原样返回，是 XSS 载体）。保留本名作为稳定别名。
from app.services.svg_sanitize import sanitize_svg as _sanitize_svg  # noqa: E402


def _has_visible_body(msg: Any) -> bool:
    """这条消息在气泡里是否还有「能看的东西」。

    判断「空 assistant 要不要保留」时不能只看正文：wuwei 每轮工具调用都会
    留一条 content="" 的 assistant 承载 tool_calls，这类确实该丢（前端渲染
    成空泡）。但下面两种是有内容的，丢了就是历史丢失：

    - **有思考**：5.5 之后思考是气泡的可见内容；
    - **有产物**：A2UI 界面 / 图表挂在 metadata 上，本身就是这条消息的内容。

    「达到最大步骤」「用户停止」这类中断轮次的最后一条 assistant 往往只有
    思考、没有正文，正是最需要保留的那条。
    """
    if getattr(msg, "reasoning_content", None):
        return True
    # 工具调用也是可见内容：前端 backendMessageMapper 会把 tool_calls 渲染成
    # 工具调用块（含参数与结果状态）。此前只看 reasoning/metadata，导致带
    # tool_calls 的空 assistant 被 continue 过滤掉 —— 用户刷新后工具调用全消失。
    if getattr(msg, "tool_calls", None):
        return True
    meta = getattr(msg, "metadata", None) or {}
    if isinstance(meta, dict):
        for key in ("a2ui", "chart"):
            value = meta.get(key)
            if isinstance(value, list) and value:
                return True
    return False


@router.post("/stream", summary="以流式方式返回 Wuwei 智能体响应")
async def stream_agent(
    request: AgentStreamRequest,
    current_user: UserModel = Depends(get_current_user),
    agent_service: AgentService = Depends(get_agent_service),
) -> StreamingResponse:
    try:
        agent_service.ensure_ready()
        await agent_service.ensure_session_access(request, current_user)
        # 智能体授权拦截：商店里看不到的智能体在这里直接 403，模型不会被
        # 唤醒（防止手改请求体塞 profile_id 越权使用）。
        # getattr 兜底：测试里的 fake service 可能没实现这个方法。
        ensure_profile_access = getattr(agent_service, "ensure_profile_access", None)
        if ensure_profile_access is not None:
            await ensure_profile_access(request, current_user)
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    # 每用户运行频率限流：llm_gate 只管"全站同时多少路"，这里防单个用户
    # 把并发配额刷满饿死别人。管理员豁免（与每日 token 配额同一豁免口径）。
    # 429 必须在返回 StreamingResponse 之前抛 —— 流一旦开始，状态码就定了。
    rate_cfg = get_settings()
    if rate_cfg.agent_stream_rate_limit > 0 and not is_admin_like(current_user.role):
        # 频控读 Redis（同步 IO）——挪到线程，别堵首 token 前的事件循环。
        allowed, reset_in = await asyncio.to_thread(
            check_window_quota,
            "agent_stream",
            str(current_user.id),
            limit=rate_cfg.agent_stream_rate_limit,
            window_seconds=rate_cfg.agent_stream_rate_window_seconds,
        )
        if not allowed:
            raise HTTPException(
                status_code=429,
                detail=f"运行过于频繁，请 {reset_in} 秒后再试",
                headers={"Retry-After": str(max(1, reset_in))},
            )

    async def event_stream():
        session_id = request.session_id or "(new)"
        try:
            async for event in agent_service.stream_chat(request, current_user):
                yield _format_sse(event["event"], event["data"])
        except Exception as exc:
            _logger.exception("stream_chat fatal error: session=%s", session_id)
            yield _format_sse("error", {
                "message": str(exc),
                "error_type": type(exc).__name__,
                "session_id": session_id,
            })

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/approvals/{approval_id}/decision", summary="提交工具调用人工审批结果")
async def decide_approval(
    request: Request,
    approval_id: str,
    payload: ApprovalDecisionRequest,
    current_user: UserModel = Depends(get_current_user),
    agent_service: AgentService = Depends(get_agent_service),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    # M6-C：审批决策是关键操作，四种结局（allow/deny/error）都落审计
    from app.services.audit_service import record, request_context

    ctx = request_context(request)
    common = {
        "actor": current_user,
        "resource_type": "approval",
        "resource_id": approval_id,
        "ip": ctx["ip"],
        "user_agent": ctx["user_agent"],
    }
    try:
        result = await agent_service.decide_approval(
            approval_id,
            status=payload.status,
            reason=payload.reason,
            modified_arguments=payload.modified_arguments,
            response=payload.response,
            current_user=current_user,
        )
    except PermissionError as exc:
        record(db, action="approval.decide", result="deny", detail={"reason": str(exc)}, **common)
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except KeyError as exc:
        record(db, action="approval.decide", result="error", detail={"reason": "not_found"}, **common)
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        record(db, action="approval.decide", result="error", detail={"reason": str(exc)}, **common)
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    record(
        db, action="approval.decide", result="allow",
        detail={"status": payload.status, "reason": payload.reason}, **common,
    )
    return result


@router.post("/decisions/{decision_id}/decision", summary="提交用户决策结果")
async def decide_user_decision(
    decision_id: str,
    request: dict[str, str],
    current_user: UserModel = Depends(get_current_user),
    agent_service: AgentService = Depends(get_agent_service),
) -> dict[str, Any]:
    from app.tools.decision_tools import resolve_decision, get_decision_session
    answer = request.get("answer", "")
    if not answer:
        raise HTTPException(status_code=400, detail="answer 不能为空")
    # 归属校验：决策挂在会话上，非本人（且非管理员）不得替他人会话作答。
    # decision_id 只有 8 位 hex，没有这道校验就是可枚举的跨用户写操作。
    decision_session = get_decision_session(decision_id)
    if decision_session is None:
        raise HTTPException(status_code=404, detail="决策不存在或已超时")
    try:
        await agent_service.ensure_session_access(
            AgentStreamRequest(message="user_decision", session_id=decision_session),
            current_user,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    resolved = await resolve_decision(decision_id, answer)
    if not resolved:
        raise HTTPException(status_code=404, detail="决策不存在或已超时")
    return {"ok": True, "decision_id": decision_id, "answer": answer}


@router.get("/capabilities", summary="当前生效模型的能力（视觉等）")
async def get_model_capabilities(
    current_user: UserModel = Depends(get_current_user),
) -> dict[str, object]:
    """前端据此决定是否允许上传图片：不支持视觉时禁用并提示。

    探测用名称启发式（见 llm_providers/capabilities.py）—— 视觉能力
    没有便宜的运行时探测，误判代价可控（后端不拦截，只影响前端提示）。
    """
    try:
        provider = resolve_active_provider()
        model = resolve_model_for_role(provider, "chat")
        return {"vision": supports_vision(model), "model": model}
    except Exception:  # noqa: BLE001 —— 未配置提供商时也不该 500
        return {"vision": False, "model": None}


@router.get("/sessions/{session_id}", summary="获取智能体会话运行状态")
async def get_session_state(
    session_id: str,
    current_user: UserModel = Depends(require_perm("conversation:view_own")),
    agent_service: AgentService = Depends(get_agent_service),
) -> dict[str, Any]:
    try:
        await agent_service.ensure_session_access(AgentStreamRequest(message="status", session_id=session_id), current_user)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return await agent_service.get_session_state(session_id)



def _serialize_messages(messages, message_times: list[str | None]) -> list[dict[str, Any]]:
    """把 Message 对象序列化成前端契约（供历史端点与分页端点共用）。

    含四类过滤与两处展示层改写，见下方逐条注释。分页端点复用同一份
    逻辑，避免两条读取路径对「哪些消息该显示」判断不一致。
    """
    result = []
    for index, msg in enumerate(messages):
        role = getattr(msg, "role", None)
        content = msg.content or ""
        if isinstance(content, list):
            # 多模态内容块 → 拼成纯文本，前端只渲染文本
            parts = []
            for block in content:
                if isinstance(block, dict):
                    parts.append(str(block.get("text") or ""))
                else:
                    parts.append(str(getattr(block, "text", "") or ""))
            content = "".join(parts)

        # ── 过滤不该出现在对话历史里的消息 ──
        # 1) system：会话的系统提示词（含模式注入的目录文档）。它属于
        #    模型上下文，不是对话内容；透出去会让用户刷新后看到一大段
        #    「你是 AgenticOS 的前端架构师…」，还以为是自己的发言。
        if role == "system":
            continue
        # 2) 纯工具调用的空 assistant：wuwei 每轮工具调用都会留一条
        #    content="" 的 assistant 承载 tool_calls。前端渲染成空白气泡，
        #    一轮里能堆十几个。它的 tool_calls 信息由后续 tool 消息承载，
        #    这里直接跳过（真正有文本的 assistant 才展示）。
        #
        #    但**有思考内容 / 有工具调用的不能跳**：5.5 之后思考是气泡的
        #    可见内容。尤其在「达到最大步骤」「用户停止」这类中断轮次里，
        #    最后一条 assistant 往往只有思考没有正文 —— 跳掉它，整轮历史
        #    就只剩「任务未完成，已达到最大步骤限制。」一句，前面的思考与
        #    工具链全部消失。
        if role == "assistant" and not content.strip() and not _has_visible_body(msg):
            continue
        # 3) 空 tool 结果（内容为空且无意义的）
        if role == "tool" and not content.strip():
            continue

        # 4) 剥掉注入的目录文档：user 消息里被拼上了「Website 模式资源速查」
        #    等 prompt 目录（模型上下文，不是用户说的话）。不清掉的话
        #    用户刷新会话会看到自己"发了一大段资源速查文档"。
        if role == "user":
            try:
                from app.services.agent.prompts import strip_all_injections

                content = strip_all_injections(content)
            except Exception:  # noqa: BLE001 -- 剥离失败按原样返回
                pass

        # 5) 步骤上限：上游写的是一句干巴巴的「任务未完成，已达到最大步骤限制。」，
        #    用户看不出「发生了什么 / 我该怎么办」。这里换成可操作的说法。
        #    只在**展示层**替换，不动上下文里的原文（那句是
        #    ThinkingHistoryCompatibilityMiddleware 的匹配键，必须与上游一致）。
        if role == "assistant" and content.strip().startswith(_MAX_STEPS_RAW_MESSAGE.rstrip("。")):
            content = _MAX_STEPS_USER_MESSAGE

        entry: dict[str, Any] = {
            "role": role,
            "content": content,
        }
        # 时间戳：优先读消息自带 metadata.created_at —— 它是 load() 在
        # 反序列化时逐条挂上的，一行 DB 对应一条消息，不会错位。
        #
        # 原先只按下标配对 load_message_timestamps：只要 load() 跳过了某条
        # 无法反序列化的消息、或上下文里多出 system / 压缩摘要消息，下标
        # 就整体偏移，前端拿到的时间要么错位、要么落空 —— 用户看到的是
        # **刷新后气泡下方时间消失**。下标作为兜底保留（老数据 metadata
        # 里没有这个键）。
        meta_for_time = getattr(msg, "metadata", None) or {}
        created = meta_for_time.get("created_at") if isinstance(meta_for_time, dict) else None
        if isinstance(created, str) and created:
            entry["created_at"] = created
        elif index < len(message_times) and message_times[index]:
            entry["created_at"] = message_times[index]
        # 思考内容必须透传：流式阶段思考靠 SSE reasoning_delta 实时显示，
        # 落库在 AIMessage.reasoning_content。不透传的话，刷新/重开会话
        # 思考就永久消失 —— 尤其「停止」发生在工具循环中间、没有最终文本
        # 的轮次（5.5），气泡会彻底变成空的。
        reasoning = getattr(msg, "reasoning_content", None)
        if reasoning:
            entry["reasoning_content"] = reasoning
        # metadata 必须透传：A2UI 界面消息挂在助手消息的
        # metadata.a2ui 里（落库时由 orchestrator 挂上），
        # 前端靠它把界面渲染回来。丢掉它 = 刷新后界面消失。
        meta = getattr(msg, "metadata", None)
        if meta:
            entry["metadata"] = meta
        if msg.tool_calls:
            entry["tool_calls"] = [
                {
                    "id": tc.id,
                    "name": tc.function.name if tc.function else "tool_call",
                    "arguments": tc.function.arguments if tc.function else None,
                }
                for tc in msg.tool_calls
            ]
        if hasattr(msg, "tool_call_id") and msg.tool_call_id:
            entry["tool_call_id"] = msg.tool_call_id
            entry["name"] = getattr(msg, "name", None)
        result.append(entry)

    return result


@router.get("/sessions/{session_id}/messages/page", summary="分页读取会话消息（游标）")
async def get_session_messages_page(
    session_id: str,
    before_id: int | None = None,
    limit: int = 50,
    current_user: UserModel = Depends(require_perm("conversation:view_own")),
    agent_service: AgentService = Depends(get_agent_service),
) -> dict[str, Any]:
    """游标分页读取历史消息，用于前端「上滑加载更早」。

    不传 ``before_id`` = 取最新一页；传上一页最早消息的 ``row_id`` = 取更早一页。
    响应 ``{"messages": [...], "has_more": bool, "next_cursor": int|null}``。

    为什么不复用 ``GET /messages`` 做 offset 分页：消息会持续追加，offset
    在新增后会整体错位（重复或漏条）；id 单调递增且稳定，适合做游标。
    """
    try:
        await agent_service.ensure_session_access(
            AgentStreamRequest(message="load_messages_page", session_id=session_id), current_user
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    # limit 收敛，防止一次拉爆内存
    page_limit = max(1, min(limit, 200))
    messages, has_more = await agent_service.storage.load_message_page(
        session_id, before_id=before_id, limit=page_limit
    )
    entries = _serialize_messages(messages, [])
    next_cursor = None
    if entries:
        # 游标取本页最早一条的 row_id（已挂在 metadata._row_id）。
        # `_row_id` 是分页内部字段，取完必须从前端可见的 metadata 里剥掉 ——
        # 它不属于消息契约，留着会污染前端消息对象并被写进 localStorage。
        first_meta = entries[0].get("metadata") or {}
        cursor_val = first_meta.get("_row_id")
        next_cursor = cursor_val if isinstance(cursor_val, int) else None
        for entry in entries:
            meta = entry.get("metadata")
            if isinstance(meta, dict) and "_row_id" in meta:
                entry["metadata"] = {k: v for k, v in meta.items() if k != "_row_id"}
    return {"messages": entries, "has_more": has_more, "next_cursor": next_cursor}


@router.get("/sessions/{session_id}/messages", summary="获取会话的完整消息历史")
async def get_session_messages(
    session_id: str,
    current_user: UserModel = Depends(require_perm("conversation:view_own")),
    agent_service: AgentService = Depends(get_agent_service),
) -> list[dict[str, Any]]:
    """加载指定会话的全部消息，用于前端刷新后恢复聊天记录。"""
    try:
        await agent_service.ensure_session_access(
            AgentStreamRequest(message="load_messages", session_id=session_id), current_user
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    session = await agent_service.storage.load(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="会话不存在")

    # 消息时间戳：只在 DB 行上有（wuwei 的 Message 对象没有 created_at）。
    # 顺序与 load() 一致，按下标配对。前端此前靠 parseInt(message.id) 从
    # 流式 id 抠时间，历史消息 id 是 "backend-0"，抠出 NaN → 时间整块消失。
    try:
        message_times = await agent_service.storage.load_message_timestamps(session_id)
    except Exception:  # noqa: BLE001 -- 时间缺失不影响消息本身
        _logger.warning("load_message_timestamps failed: session=%s", session_id, exc_info=True)
        message_times = []

    # ── 中断恢复：进程崩溃/发版重启时，run 还没走到「挂 metadata 落库」，
    # 该轮的 A2UI 界面/图表还留在 Redis 持久化队列里。会话被重新打开的
    # 时刻把它们补挂到最后一条助手消息（内存合并，不改历史落库），然后
    # 清掉队列 —— 用户刷新页面就能看到中断前生成的界面，而不是干文本。
    try:
        from app.services import session_artifacts

        for kind, meta_key in (("a2ui", "a2ui"), ("chart", "chart")):
            pending = session_artifacts.read_all(kind, session_id)
            if not pending:
                continue
            for msg in reversed(session.context._messages):
                if getattr(msg, "role", None) == "assistant":
                    meta = dict(getattr(msg, "metadata", None) or {})
                    prev = meta.get(meta_key)
                    meta[meta_key] = (prev or []) + pending if isinstance(prev, list) else pending
                    try:
                        msg.metadata = meta
                    except Exception:  # noqa: BLE001
                        _logger.warning("interrupt-recovery attach %s failed", kind, exc_info=True)
                    break
            session_artifacts.clear(kind, session_id)
            _logger.info(
                "interrupt-recovery: attached %d %s artifacts to session %s",
                len(pending), kind, session_id[:12],
            )
    except Exception:  # noqa: BLE001 -- 恢复失败不影响正常加载
        _logger.warning("interrupt recovery failed", exc_info=True)

    return _serialize_messages(session.context._messages, message_times)


# 会话工作区里允许通过带鉴权端点读取的文件名（图片内联展示，其余下载）。
# 覆盖生图工具的 png/jpg、analyze_with_pandas 的 csv/xlsx/json 导出，
# 以及模型直接写到工作区根目录的 html 产物（如 write_text_file(index.html)）。
# 注意：正则必须禁止 `/`、`..` 等路径成分，路径穿越由后续的 resolve/relative_to 兜底。
_IMAGE_OUTPUT_RE = re.compile(
    # css/js/svg/字体：html 产物用相对路径引用同目录资源（<link href="style.css">），
    # 前端预览会经本端点把资源抓回内联进 srcDoc，所以必须放行这些扩展名。
    # 中文文件名（「Q4营收统计表.xlsx」等）必须放行 —— 此前只允许 ASCII，
    # 中文产物在下载/预览时被判「非法文件名」。
    r"^[\w\u4e00-\u9fff][\w\u4e00-\u9fff .()（）_\-]*\.(?:csv|xlsx|xls|docx|doc|pptx|ppt|pdf|json|jsonl|txt|md|markdown|html?|png|jpe?g|webp|gif|svg|bmp|css|js|jsx|ts|tsx|mjs|py|java|go|rs|c|cpp|sh|sql|yaml|yml|xml|log|ini|toml|woff2?|ttf|eot|ico|zip)$",
    re.I,
)

# 图片内联给 <img> 用，其余类型作为附件下载。
_INLINE_OUTPUT_EXTENSIONS = frozenset({"png", "jpg", "jpeg", "webp", "gif", "svg", "ico"})


def _attachment_disposition(filename: str) -> str:
    """RFC 5987：中文文件名用 filename*=UTF-8'' 传递，附 ASCII 回退名。

    HTTP 头是 latin-1，直接塞中文会抛 UnicodeEncodeError → 产物下载/预览
    500（前端报 "'latin-1' codec can't encode characters in position 37-38"）。
    """
    from urllib.parse import quote

    ascii_name = filename.encode("ascii", "ignore").decode("ascii") or "download"
    # 去掉引号/反斜杠，避免破坏 header 语法（filename 已过白名单正则，双保险）
    ascii_name = ascii_name.replace('"', "").replace("\\", "")
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"


# 显式覆盖 mimetypes 在部分系统上识别不全的类型（xlsx 尤其常见）。
_OUTPUT_MEDIA_TYPES = {
    "csv": "text/csv",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "json": "application/json",
    "txt": "text/plain",
    "md": "text/markdown",
    "html": "text/html",
    "htm": "text/html",
    "css": "text/css",
    "js": "application/javascript",
    "mjs": "application/javascript",
    "svg": "image/svg+xml",
    "woff": "font/woff",
    "woff2": "font/woff2",
    "ttf": "font/ttf",
    "eot": "application/vnd.ms-fontobject",
    "ico": "image/x-icon",
    "jsonl": "application/json",
    "markdown": "text/markdown",
    "yaml": "application/yaml",
    "yml": "application/yaml",
    "log": "text/plain",
    "py": "text/x-python",
    "sh": "text/x-shellscript",
    "sql": "text/plain",
    "zip": "application/zip",
}


@router.get(
    "/sessions/{session_id}/outputs/{filename}/preview",
    summary="产物在线预览页（xlsx/docx/csv/md/txt）",
)
async def preview_session_output(
    session_id: str,
    filename: str,
    current_user: UserModel = Depends(require_perm("artifact:download")),
    agent_service: AgentService = Depends(get_agent_service),
):
    """把会话产物渲染成 HTML 预览页：表格/文档/文本直接可读，无需下载。"""
    from fastapi.responses import HTMLResponse

    from app.core.data_path import workspace_dir
    from app.services.preview_render import PREVIEW_CSS, render_file_preview_html

    try:
        await agent_service.ensure_session_access(
            AgentStreamRequest(message="preview_output_file", session_id=session_id), current_user
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    if not _IMAGE_OUTPUT_RE.match(filename or ""):
        raise HTTPException(status_code=400, detail="非法文件名")

    ws_root = workspace_dir(current_user.id, session_id).resolve()
    out_dir = (ws_root / "outputs").resolve()
    candidate = (out_dir / filename).resolve()
    try:
        candidate.relative_to(out_dir)
    except ValueError:
        raise HTTPException(status_code=400, detail="非法文件名") from None
    if not candidate.is_file():
        root_candidate = (ws_root / filename).resolve()
        try:
            root_candidate.relative_to(ws_root)
        except ValueError:
            raise HTTPException(status_code=400, detail="非法文件名") from None
        if not root_candidate.is_file():
            raise HTTPException(status_code=404, detail="文件不存在")
        candidate = root_candidate

    body = render_file_preview_html(candidate, title=filename)
    if not body:
        raise HTTPException(status_code=415, detail="该文件类型暂不支持在线预览，请下载查看")

    from html import escape as _escape

    page = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_escape(filename)}</title>
<style>
  body {{ margin:0; background:#fafafa; padding:28px 20px; font-family:-apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif; }}
  .wrap {{ max-width:1200px; margin:0 auto; }}
  {PREVIEW_CSS}
</style></head>
<body><main class="wrap">{body}</main></body></html>"""
    return HTMLResponse(page)


@router.get("/sessions/{session_id}/outputs/{filename:path}", summary="读取会话工作区里的产物文件")
async def get_session_output_image(
    session_id: str,
    filename: str,
    current_user: UserModel = Depends(require_perm("artifact:download")),
    agent_service: AgentService = Depends(get_agent_service),
):
    """读取落在会话工作区 ``outputs/`` 的产物文件。

    工作区不在任何 StaticFiles 挂载下（不能公开读），所以走带鉴权的端点：
    先校验会话归属，再把文件名限制为白名单扩展名，避免路径穿越。
    图片内联返回供聊天流里的 ``<img>`` 使用；csv/xlsx/json 等以附件下载。
    """
    from fastapi.responses import FileResponse
    from app.core.data_path import workspace_dir

    try:
        await agent_service.ensure_session_access(
            AgentStreamRequest(message="load_output_file", session_id=session_id), current_user
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    # 允许子目录路径（css/style.css、js/app.js）。
    #
    # 为什么（2026-12-08）：模型产出的网站常写成多文件结构
    # （index.html + css/style.css + js/app.js）。此前只接受**裸文件名**，
    # 前端把 "css/style.css" 截成 "style.css" 去请求 → 404 → 预览里
    # 样式/脚本全丢，而用户下载整个目录后本地打开完全正常。
    #
    # 安全：逐段校验扩展名白名单 + resolve/relative_to 双重越界检查，
    # 不允许 .. / 绝对路径 / 隐藏文件。
    raw = (filename or "").replace("\\", "/").strip("/")
    if not raw or ".." in raw.split("/") or any(p.startswith(".") for p in raw.split("/")):
        raise HTTPException(status_code=400, detail="非法文件名")
    if not _IMAGE_OUTPUT_RE.match(raw.rsplit("/", 1)[-1]):
        raise HTTPException(status_code=400, detail="非法文件名")

    ws_root = workspace_dir(current_user.id, session_id).resolve()
    out_dir = (ws_root / "outputs").resolve()

    def _resolve_inside(base, rel):
        """把 rel 解析到 base 内，越界返回 None。"""
        try:
            cand = (base / rel).resolve()
            cand.relative_to(base)
        except (ValueError, OSError):
            return None
        return cand

    # 产物既可能落在 outputs/（生图 / pandas 导出），也可能直接写在会话工作区
    # 根目录（模型用 write_text_file("index.html") 写网页）。两处都找。
    candidate = _resolve_inside(out_dir, raw)
    if candidate is None:
        raise HTTPException(status_code=400, detail="非法文件名")
    if not candidate.is_file():
        root_candidate = _resolve_inside(ws_root, raw)
        if root_candidate is None:
            raise HTTPException(status_code=400, detail="非法文件名")
        if not root_candidate.is_file():
            raise HTTPException(status_code=404, detail="文件不存在")
        candidate = root_candidate

    import mimetypes

    ext = candidate.suffix.lower().lstrip(".")
    media_type, _ = mimetypes.guess_type(str(candidate))
    media_type = _OUTPUT_MEDIA_TYPES.get(ext, media_type or "application/octet-stream")
    # 图片内联展示，其余以附件下载。中文文件名不能直接塞进 Content-Disposition
    # （HTTP 头是 latin-1）——用 RFC 5987 filename*=UTF-8'' 并提供 ASCII 回退名。
    disposition = "inline" if ext in _INLINE_OUTPUT_EXTENSIONS else _attachment_disposition(filename)
    if disposition != "inline":
        headers = {
            "Cache-Control": "private, max-age=300",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": disposition,
        }
    else:
        headers = {
            "Cache-Control": "private, max-age=300",
            "X-Content-Type-Options": "nosniff",
        }
    return FileResponse(
        candidate,
        media_type=media_type,
        headers={
            "Cache-Control": "private, max-age=300",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": disposition,
        },
    )


@router.get(
    "/sessions/{session_id}/uploads/{filename}",
    summary="读取会话上传的附件（供消息里的图片预览）",
)
async def get_session_upload(
    session_id: str,
    filename: str,
    current_user: UserModel = Depends(require_perm("artifact:download")),
    agent_service: AgentService = Depends(get_agent_service),
):
    """按服务端路径读回会话上传的附件。

    为什么需要这个端点（2026-12-04）：前端附件预览此前用
    ``URL.createObjectURL(file)`` 生成 ``blob:`` URL，只在组件卸载时统一
    revoke。用户切走页面再回来（或刷新后从 localStorage 恢复消息）时，
    blob URL 已失效而消息里还留着它 → 图片裂开。附件必须走**服务端 URL**，
    由后端按会话归属鉴权读盘。

    安全边界与产物端点同口径：
    - 先 ``ensure_session_access`` 校验会话归属（别人的会话读不到）；
    - 文件名走白名单正则（无 ``/``、无 ``..``），再 ``resolve()`` +
      ``relative_to()`` 双重确认没有逃出 ``uploads/``。
    """
    from fastapi.responses import FileResponse

    from app.core.data_path import workspace_dir

    try:
        await agent_service.ensure_session_access(
            AgentStreamRequest(message="load_upload", session_id=session_id), current_user
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    # 复用产物端点的文件名白名单（只放行已知安全扩展名、禁止路径分隔符）
    if not _IMAGE_OUTPUT_RE.match(filename or ""):
        raise HTTPException(status_code=400, detail="非法文件名")

    ws_root = workspace_dir(current_user.id, session_id).resolve()
    upload_dir = (ws_root / "uploads").resolve()
    candidate = (upload_dir / filename).resolve()
    try:
        candidate.relative_to(upload_dir)
    except ValueError:
        raise HTTPException(status_code=400, detail="非法文件名") from None
    if not candidate.is_file():
        raise HTTPException(status_code=404, detail="附件不存在")

    import mimetypes

    ext = candidate.suffix.lower().lstrip(".")
    media_type, _ = mimetypes.guess_type(str(candidate))
    media_type = _OUTPUT_MEDIA_TYPES.get(ext, media_type or "application/octet-stream")
    # 图片内联（消息里 <img> 直接用），其余按附件下载（中文名走 RFC 5987）
    disposition = "inline" if ext in _INLINE_OUTPUT_EXTENSIONS else _attachment_disposition(filename)
    headers = {
        # private：只允许浏览器私有缓存，不进共享代理
        "Cache-Control": "private, max-age=3600",
        "X-Content-Type-Options": "nosniff",
    }
    if disposition != "inline":
        headers["Content-Disposition"] = disposition
    return FileResponse(candidate, media_type=media_type, headers=headers)


@router.get("/sessions", summary="获取当前用户的会话列表")
async def list_sessions(
    current_user: UserModel = Depends(get_current_user),
    agent_service: AgentService = Depends(get_agent_service),
) -> list[dict[str, Any]]:
    return await agent_service.list_user_sessions(current_user.id)


@router.get("/sessions/{session_id}/artifacts", summary="获取会话关联的最新制品（PPT/网站/表格）")
async def get_session_artifacts(
    session_id: str,
    current_user: UserModel = Depends(get_current_user),
    agent_service: AgentService = Depends(get_agent_service),
) -> dict[str, Any]:
    """用于会话重新打开时恢复 PPT/website/表格 预览面板。"""
    try:
        await agent_service.ensure_session_access(
            AgentStreamRequest(message="load_artifacts", session_id=session_id), current_user
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    result: dict[str, Any] = {
        "ppt_artifact": None,
        "website_artifact": None,
        "sheet_artifact": None,
        "document_artifact": None,
    }

    # PPT：取该会话最新的 artifact，裁剪字段（不带 deck_json，避免传输 150KB+ 大字段）
    try:
        ppt = await agent_service.ppt_artifacts.get_latest_for_session(session_id)
    except Exception:
        _logger.exception("get_latest_for_session failed: session=%s", session_id)
        ppt = None
    if ppt:
        metadata = ppt.get("metadata") or {}
        result["ppt_artifact"] = {
            "artifact_id": ppt.get("artifact_id"),
            "session_id": ppt.get("session_id"),
            "title": ppt.get("title"),
            "slide_count": ppt.get("slide_count"),
            "html": ppt.get("html"),
            "theme": ppt.get("theme") or metadata.get("theme"),
        }

    # website：从 data/websites/{u*_s{session}_v*} 的 dist 重建
    # （刷新页面后恢复网站预览面板；此前该字段恒为 null，导致刷新即丢失）
    try:
        website = await agent_service.get_latest_website_artifact(session_id)
    except Exception:
        _logger.exception("get_latest_website_artifact failed: session=%s", session_id)
        website = None
    if website:
        slug = website.get("project_slug") or ""
        # 预览地址：优先给带签名的静态托管 URL（浏览器原生加载，可缓存、
        # 支持相对路径、不用内联 100KB 字符串）。签名绑定当前用户 + 会话 +
        # 项目，且**不落 nginx**，不构成「绕过审批发布」。
        preview_url = None
        if slug:
            try:
                from app.api.v1.endpoints.website_preview import issue_preview_token

                token = issue_preview_token(
                    user_id=current_user.id, session_id=session_id, slug=slug
                )
                preview_url = f"/api/v1/website/preview/{slug}/{token}/"
            except Exception:  # noqa: BLE001 -- 签发失败退回内联 HTML
                _logger.warning("preview token issue failed: session=%s", session_id, exc_info=True)
        result["website_artifact"] = {
            "artifact_id": website.get("artifact_id"),
            "session_id": website.get("session_id"),
            "title": website.get("title"),
            "project_slug": slug,
            "stack": website.get("stack"),
            "preview_url": preview_url,
            # 保留内联 HTML 作为降级路径（preview_url 不可用时的兜底）
            "preview_html": website.get("preview_html"),
        }

    # 表格：从 data/sheets/{u*_s{session}_v*}/workbook.json 重建
    try:
        sheet = await agent_service.get_latest_sheet_artifact(session_id)
    except Exception:
        _logger.exception("get_latest_sheet_artifact failed: session=%s", session_id)
        sheet = None
    if sheet:
        result["sheet_artifact"] = sheet

    try:
        document = await agent_service.get_latest_document_artifact(session_id)
    except Exception:
        _logger.exception("get_latest_document_artifact failed: session=%s", session_id)
        document = None
    if document:
        result["document_artifact"] = document

    return result


@router.put("/sessions/{session_id}/documents/{directory}", summary="保存用户对文档产物的修改")
async def save_document_artifact(
    session_id: str,
    directory: str,
    payload: dict[str, Any],
    current_user: UserModel = Depends(get_current_user),
) -> dict[str, Any]:
    """把编辑器里的最新快照写回 data/documents/{directory}/document.json。"""
    try:
        await get_agent_service().ensure_session_access(
            AgentStreamRequest(message="save_document", session_id=session_id), current_user
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    from app.core.data_path import DOCUMENTS_DIR, parse_dir_name
    from app.services.office.document_service import read_snapshot, write_snapshot

    if not _VERSION_DIR_RE.match(directory):
        raise HTTPException(status_code=400, detail="非法的文档版本目录名")
    parsed_dir = parse_dir_name(directory)
    if parsed_dir is None or parsed_dir[0] != current_user.id or parsed_dir[1] != session_id:
        raise HTTPException(status_code=403, detail="无权修改该文档版本目录")

    snapshot = payload.get("snapshot")
    if not isinstance(snapshot, dict) or not (snapshot.get("body") or {}).get("dataStream"):
        raise HTTPException(status_code=400, detail="文档快照格式不合法：缺少 body.dataStream")

    base_dir = DOCUMENTS_DIR.resolve()
    target = (base_dir / directory).resolve()
    if not target.is_relative_to(base_dir):
        raise HTTPException(status_code=400, detail="非法的文档版本目录名")
    if not target.is_dir():
        raise HTTPException(status_code=404, detail="该文档产物不存在")
    if read_snapshot(target) is None:
        raise HTTPException(status_code=500, detail="该文档产物已损坏，无法保存")

    write_snapshot(target, snapshot)
    return {"ok": True, "directory": directory}


@router.put("/sessions/{session_id}/sheets/{directory}", summary="保存用户对表格产物的修改")
async def save_sheet_artifact(
    session_id: str,
    directory: str,
    payload: dict[str, Any],
    current_user: UserModel = Depends(get_current_user),
) -> dict[str, Any]:
    """把编辑器里的最新快照写回 data/sheets/{directory}/workbook.json。

    校验两点：目录名必须匹配版本目录的正则（防路径穿越），快照必须带
    sheetOrder/sheets（否则打开就是空表）。
    """
    try:
        await get_agent_service().ensure_session_access(
            AgentStreamRequest(message="save_sheet", session_id=session_id), current_user
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    from app.core.data_path import SHEETS_DIR, parse_dir_name
    from app.services.office.service import read_snapshot, write_snapshot

    if not _SHEET_DIR_RE.match(directory):
        raise HTTPException(status_code=400, detail="非法的表格版本目录名")
    parsed_dir = parse_dir_name(directory)
    if parsed_dir is None or parsed_dir[0] != current_user.id or parsed_dir[1] != session_id:
        raise HTTPException(status_code=403, detail="无权修改该表格版本目录")

    snapshot = payload.get("snapshot")
    if not isinstance(snapshot, dict) or not snapshot.get("sheetOrder"):
        raise HTTPException(status_code=400, detail="表格快照格式不合法：缺少 sheetOrder")

    base_dir = SHEETS_DIR.resolve()
    target = (base_dir / directory).resolve()
    if not target.is_relative_to(base_dir):
        raise HTTPException(status_code=400, detail="非法的表格版本目录名")
    if not target.is_dir():
        raise HTTPException(status_code=404, detail="该表格产物不存在")
    if read_snapshot(target) is None:
        raise HTTPException(status_code=500, detail="该表格产物已损坏，无法保存")

    write_snapshot(target, snapshot)
    return {"ok": True, "directory": directory}


@router.get("/sessions/{session_id}/versions", summary="列出会话的全部产物版本")
async def list_session_versions(
    session_id: str,
    current_user: UserModel = Depends(get_current_user),
    agent_service: AgentService = Depends(get_agent_service),
) -> dict[str, Any]:
    """列出该会话的 PPT / 网站历史版本（最新在前）。

    PPT 版本来自 ppt_artifacts 表（每轮生成一条记录）；网站版本来自每轮产物快照。
    """
    try:
        await agent_service.ensure_session_access(
            AgentStreamRequest(message="list_versions", session_id=session_id), current_user
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    from app.services.artifact_version_service import list_session_versions as _list

    versions = await _list(session_id, agent_service.ppt_artifacts)
    return {"versions": versions}


@router.get(
    "/sessions/{session_id}/versions/{kind}/{reference}",
    summary="加载指定版本的产物（website/sheet 版本号 / ppt 的 artifact_id）",
)
async def get_session_version(
    session_id: str,
    kind: str,
    reference: str,
    current_user: UserModel = Depends(get_current_user),
    agent_service: AgentService = Depends(get_agent_service),
) -> dict[str, Any]:
    """按版本引用加载产物，供"查看历史版本"使用。"""
    try:
        await agent_service.ensure_session_access(
            AgentStreamRequest(message="get_version", session_id=session_id), current_user
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    if kind == "website":
        from app.services.artifact_version_service import build_website_version_artifact

        try:
            version_no = int(reference.lstrip("vV"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="非法的网站版本号") from exc
        artifact = await asyncio.to_thread(
            build_website_version_artifact, session_id, version_no
        )
        if artifact is None:
            raise HTTPException(status_code=404, detail="该版本的网站产物不存在")
        return {"website_artifact": artifact}

    if kind == "document":
        from app.services.artifact_version_service import load_document_version

        try:
            version_no = int(reference.lstrip("vV"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="非法的文档版本号") from exc
        artifact = await asyncio.to_thread(load_document_version, session_id, version_no)
        if artifact is None:
            raise HTTPException(status_code=404, detail="该版本的文档产物不存在")
        return {"document_artifact": artifact}

    if kind == "sheet":
        from app.services.artifact_version_service import load_sheet_version

        try:
            version_no = int(reference.lstrip("vV"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="非法的表格版本号") from exc
        artifact = await asyncio.to_thread(load_sheet_version, session_id, version_no)
        if artifact is None:
            raise HTTPException(status_code=404, detail="该版本的表格产物不存在")
        return {"sheet_artifact": artifact}

    if kind == "ppt":
        try:
            artifact = await agent_service.ppt_artifacts.get(reference)
        except Exception:
            _logger.exception("get ppt version failed: artifact_id=%s", reference)
            artifact = None
        if artifact is None or artifact.get("session_id") != session_id:
            raise HTTPException(status_code=404, detail="该版本的 PPT 产物不存在")
        metadata = artifact.get("metadata") or {}
        return {
            "ppt_artifact": {
                "artifact_id": artifact.get("artifact_id"),
                "session_id": artifact.get("session_id"),
                "title": artifact.get("title"),
                "slide_count": artifact.get("slide_count"),
                "html": artifact.get("html"),
                "theme": artifact.get("theme") or metadata.get("theme"),
            }
        }

    raise HTTPException(status_code=400, detail=f"不支持的产物类型: {kind}")


@router.patch("/sessions/{session_id}/title", summary="重命名会话标题")
async def rename_session(
    session_id: str,
    payload: dict[str, Any],
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """改会话展示标题（存 metadata.title，与会话列表读取口径一致）。

    只有会话归属者能改；标题做长度与空白校验。这是纯展示字段，
    不影响消息内容与产物。
    """
    raw = payload.get("title")
    if not isinstance(raw, str):
        raise HTTPException(status_code=400, detail="title 必须是字符串")
    title = raw.strip()
    if not title:
        raise HTTPException(status_code=400, detail="标题不能为空")
    if len(title) > 120:
        raise HTTPException(status_code=400, detail="标题不能超过 120 个字符")

    row = db.get(AgentSessionModel, session_id)
    if row is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    # 归属校验：只能改自己的会话（管理员也不改他人，避免误操作）
    if row.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="无权修改该会话")

    import json as _json

    try:
        metadata = _json.loads(row.metadata_json or "{}")
    except (TypeError, ValueError):
        metadata = {}
    if not isinstance(metadata, dict):
        metadata = {}
    metadata["title"] = title
    row.metadata_json = _json.dumps(metadata, ensure_ascii=False)
    db.commit()

    return {"status": "renamed", "session_id": session_id, "title": title}


@router.delete("/sessions/{session_id}", summary="删除指定会话")
async def delete_session(
    session_id: str,
    current_user: UserModel = Depends(require_perm("conversation:delete_own")),
    agent_service: AgentService = Depends(get_agent_service),
) -> dict[str, str]:
    try:
        await agent_service.delete_session(session_id, current_user)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return {"status": "deleted", "session_id": session_id}


@router.get("/artifacts/{artifact_id}", summary="获取 PPT 制品预览")
async def get_ppt_artifact(
    artifact_id: str,
    current_user: UserModel = Depends(require_perm("artifact:download")),
    agent_service: AgentService = Depends(get_agent_service),
) -> dict[str, Any]:
    try:
        artifact = await agent_service.get_ppt_artifact(artifact_id, current_user=current_user)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if artifact is None:
        raise HTTPException(status_code=404, detail="PPT 制品不存在。")
    return artifact


@router.get("/ppt/preview/{artifact_id}", summary="PPT SVG 实时预览")
async def preview_pptx(
    artifact_id: str,
    current_user: UserModel = Depends(require_perm("artifact:download")),
    agent_service: AgentService = Depends(get_agent_service),
) -> Response:
    """Return an HTML page that displays all SVG slides with keyboard navigation."""
    artifact = await agent_service.get_ppt_artifact(artifact_id, current_user)
    if artifact is None:
        raise HTTPException(status_code=404, detail=f"PPT 产物 {artifact_id} 不存在")

    svgs = agent_service.ppt_artifacts.extract_svgs_from_artifact(artifact)
    if not svgs:
        raise HTTPException(status_code=400, detail="产物中没有可用的幻灯片")

    slides_html = "".join(_sanitize_svg(svg) for svg in svgs)
    # 对 title 进行 HTML 转义防止 XSS
    import html
    safe_title = html.escape(artifact.get("title", "PPT Preview"), quote=True)
    html_content = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="utf-8"/><meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>{safe_title}</title>
<style>
* {{ margin:0; padding:0; box-sizing:border-box; }}
body {{ background:#0f0f0f; color:#e0e0e0; font-family:Inter,Noto Sans SC,sans-serif; overflow:hidden; }}
#counter {{ position:fixed; top:16px; right:24px; z-index:100; font-size:13px; color:#888; font-variant-numeric:tabular-nums; }}
#deck {{ display:flex; flex-direction:column; align-items:center; gap:8px; padding:16px; overflow-y:auto; height:100vh; scroll-snap-type:y mandatory; }}
.slide {{ scroll-snap-align:start; width:100%; max-width:1280px; flex-shrink:0; }}
.slide svg {{ width:100%; height:auto; display:block; border-radius:8px; box-shadow:0 4px 24px rgba(0,0,0,.5); }}
.notes {{ max-width:1280px; margin:4px auto 24px; padding:12px 20px; background:#1a1a1a; border-left:3px solid #444; border-radius:4px; font-size:13px; color:#999; line-height:1.6; white-space:pre-wrap; display:none; }}
.notes.visible {{ display:block; }}
</style></head>
<body>
<div id="counter">1 / {len(svgs)}</div>
<div id="deck">{slides_html}</div>
<script>
(function() {{
  var slides = document.querySelectorAll('.slide');
  var counter = document.getElementById('counter');
  var current = 0;
  function show(i) {{
    current = Math.max(0, Math.min(i, slides.length - 1));
    slides[current].scrollIntoView({{ behavior:'smooth', block:'start' }});
    counter.textContent = (current + 1) + ' / ' + slides.length;
  }}
  document.addEventListener('keydown', function(e) {{
    if (e.key === 'ArrowDown' || e.key === 'ArrowRight' || e.key === 'j') {{ e.preventDefault(); show(current + 1); }}
    if (e.key === 'ArrowUp' || e.key === 'ArrowLeft' || e.key === 'k') {{ e.preventDefault(); show(current - 1); }}
    if (e.key === 'Home') {{ e.preventDefault(); show(0); }}
    if (e.key === 'End') {{ e.preventDefault(); show(slides.length - 1); }}
    if (e.key === 'n') {{
      e.preventDefault();
      document.querySelectorAll('.notes').forEach(function(n) {{ n.classList.toggle('visible'); }});
    }}
  }});
  // Wrap each SVG in a slide container
  document.querySelectorAll('#deck > svg').forEach(function(svg) {{
    var div = document.createElement('div');
    div.className = 'slide';
    svg.parentNode.insertBefore(div, svg);
    div.appendChild(svg);
  }});
  slides = document.querySelectorAll('.slide');
}})();
</script>
</body></html>"""
    return Response(
        content=html_content,
        media_type="text/html; charset=utf-8",
        # 同源预览页：允许内联脚本（翻页导航）和内联样式，但禁止外联脚本 /
        # 网络连接 / frame 嵌套，SVG 中的注入脚本拿不到 cookie 也发不出请求。
        headers={
            "Content-Security-Policy": (
                "default-src 'none'; script-src 'unsafe-inline'; "
                "style-src 'unsafe-inline'; img-src data:; connect-src 'none'; "
                "frame-ancestors 'none'; base-uri 'none'"
            ),
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/ppt/editor/{artifact_id}", summary="PPT SVG 实时编辑器")
async def ppt_editor(
    artifact_id: str,
    current_user: UserModel = Depends(get_current_user),
    agent_service: AgentService = Depends(get_agent_service),
) -> Response:
    """Return an HTML page for editing SVG slides with live preview."""
    artifact = await agent_service.get_ppt_artifact(artifact_id, current_user)
    if artifact is None:
        raise HTTPException(status_code=404, detail=f"PPT 产物 {artifact_id} 不存在")

    svgs = agent_service.ppt_artifacts.extract_svgs_from_artifact(artifact)
    if not svgs:
        raise HTTPException(status_code=400, detail="产物中没有可用的幻灯片")

    import json
    from html import escape as _html_escape

    # XSS 防护：
    # 1) title 走 HTML 转义后插入 <title>/<h2>；
    # 2) svgs_json / artifact_id 用 JSON 编码并把 < > & 转为 \uXXXX，
    #    防止内容里的 </script> 提前闭合脚本标签；
    # 3) 插入预览 DOM 时经 DOMParser 清洗（见前端 sanitizeSvg）。
    svgs_json = (
        json.dumps(svgs, ensure_ascii=False)
        .replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
    )
    artifact_id_js = json.dumps(str(artifact_id)).replace("<", "\\u003c")
    title = _html_escape(str(artifact.get("title", "PPT Editor")))

    html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>{title} - 编辑器</title>
<style>
* {{ margin:0; padding:0; box-sizing:border-box; }}
body {{ font-family:Inter,Noto Sans SC,system-ui,sans-serif; background:#f8fafc; color:#1e293b; }}
.app {{ display:flex; height:100vh; }}
.sidebar {{ width:240px; background:#fff; border-right:1px solid #e2e8f0; display:flex; flex-direction:column; }}
.sidebar-header {{ padding:16px; border-bottom:1px solid #e2e8f0; }}
.sidebar-header h2 {{ font-size:14px; font-weight:600; color:#0f172a; }}
.sidebar-header p {{ font-size:11px; color:#64748b; margin-top:4px; }}
.slide-list {{ flex:1; overflow-y:auto; padding:12px; }}
.slide-thumb {{ cursor:pointer; margin-bottom:12px; border:2px solid transparent; border-radius:8px; overflow:hidden; transition:all 0.15s; }}
.slide-thumb:hover {{ border-color:#94a3b8; }}
.slide-thumb.active {{ border-color:#3b82f6; box-shadow:0 0 0 3px rgba(59,130,246,0.2); }}
.slide-thumb svg {{ width:100%; height:auto; display:block; }}
.slide-thumb .slide-num {{ font-size:11px; color:#64748b; padding:4px 8px; background:#f1f5f9; text-align:center; }}
.main {{ flex:1; display:flex; flex-direction:column; }}
.toolbar {{ height:56px; background:#fff; border-bottom:1px solid #e2e8f0; display:flex; align-items:center; padding:0 20px; gap:8px; }}
.toolbar button {{ padding:8px 16px; border:1px solid #e2e8f0; background:#fff; border-radius:8px; cursor:pointer; font-size:13px; font-weight:500; transition:all 0.15s; }}
.toolbar button:hover {{ background:#f8fafc; border-color:#94a3b8; }}
.toolbar button.primary {{ background:#3b82f6; color:#fff; border-color:#3b82f6; }}
.toolbar button.primary:hover {{ background:#2563eb; }}
.toolbar .spacer {{ flex:1; }}
.toolbar .page-info {{ font-size:13px; color:#64748b; font-variant-numeric:tabular-nums; }}
.editor-area {{ flex:1; display:flex; overflow:hidden; }}
.preview-panel {{ flex:1; overflow:auto; padding:32px; background:#f1f5f9; display:flex; align-items:flex-start; justify-content:center; }}
.preview-container {{ width:100%; max-width:960px; background:#fff; border-radius:12px; box-shadow:0 4px 24px rgba(0,0,0,0.08); overflow:hidden; }}
.preview-container svg {{ width:100%; height:auto; display:block; }}
.code-panel {{ width:480px; background:#1e293b; border-left:1px solid #334155; display:flex; flex-direction:column; }}
.code-header {{ padding:12px 16px; background:#0f172a; border-bottom:1px solid #334155; display:flex; align-items:center; justify-content:space-between; }}
.code-header span {{ font-size:12px; color:#94a3b8; font-weight:500; }}
.code-header button {{ padding:4px 12px; background:#334155; border:none; border-radius:6px; color:#e2e8f0; font-size:12px; cursor:pointer; }}
.code-header button:hover {{ background:#475569; }}
.code-editor {{ flex:1; overflow:hidden; }}
.code-editor textarea {{ width:100%; height:100%; padding:16px; background:#0f172a; color:#e2e8f0; border:none; font-family:'JetBrains Mono','Fira Code',monospace; font-size:13px; line-height:1.6; resize:none; outline:none; tab-size:2; }}
.status-bar {{ height:32px; background:#fff; border-top:1px solid #e2e8f0; display:flex; align-items:center; padding:0 16px; font-size:11px; color:#64748b; }}
.status-bar .saved {{ color:#22c55e; }}
.status-bar .modified {{ color:#f59e0b; }}
</style>
</head>
<body>
<div class="app">
  <div class="sidebar">
    <div class="sidebar-header">
      <h2>{title}</h2>
      <p>{len(svgs)} 页幻灯片</p>
    </div>
    <div class="slide-list" id="slideList"></div>
  </div>
  <div class="main">
    <div class="toolbar">
      <button onclick="prevSlide()" id="btnPrev">◀ 上一页</button>
      <button onclick="nextSlide()" id="btnNext">下一页 ▶</button>
      <span class="page-info" id="pageInfo">-</span>
      <div class="spacer"></div>
      <button onclick="applyChanges()" class="primary" id="btnApply">应用修改</button>
      <button onclick="saveAll()">保存全部</button>
    </div>
    <div class="editor-area">
      <div class="preview-panel">
        <div class="preview-container" id="preview"></div>
      </div>
      <div class="code-panel">
        <div class="code-header">
          <span>SVG 源码</span>
          <button onclick="formatCode()">格式化</button>
        </div>
        <div class="code-editor">
          <textarea id="codeEditor" spellcheck="false"></textarea>
        </div>
      </div>
    </div>
    <div class="status-bar">
      <span id="statusText">就绪</span>
      <div class="spacer"></div>
      <span id="saveStatus" class="saved">● 已保存</span>
    </div>
  </div>
</div>
<script>
const artifactId = {artifact_id_js};
let svgs = {svgs_json};
let currentSlide = 0;
let modified = {{}};

// ── XSS 安全插入：DOMParser 解析 + 清洗 script/on* 危险内容 ──
function sanitizeSvgRoot(markup) {{
  try {{
    const doc = new DOMParser().parseFromString(String(markup || ''), 'image/svg+xml');
    if (!doc || doc.querySelector('parsererror')) return null;
    const root = doc.documentElement;
    if (!root || (root.nodeName || '').toLowerCase() !== 'svg') return null;
    // 移除可执行/嵌套文档元素
    doc.querySelectorAll('script, foreignObject, iframe, object, embed').forEach(function (node) {{
      node.parentNode && node.parentNode.removeChild(node);
    }});
    // 移除事件处理器属性与危险 URL 协议
    doc.querySelectorAll('*').forEach(function (el) {{
      Array.prototype.slice.call(el.attributes || []).forEach(function (attr) {{
        const name = (attr.name || '').toLowerCase();
        const value = String(attr.value || '');
        if (name.indexOf('on') === 0) {{
          el.removeAttribute(attr.name);
          return;
        }}
        if ((name === 'href' || name === 'xlink:href' || name === 'src') &&
            /^\\s*(javascript|vbscript|data:text\\/html)/i.test(value.trim())) {{
          el.removeAttribute(attr.name);
        }}
      }});
    }});
    return root;
  }} catch (e) {{
    return null;
  }}
}}

function setSafeSvg(container, markup) {{
  if (!container) return;
  container.textContent = '';
  const root = sanitizeSvgRoot(markup);
  if (root) container.appendChild(document.importNode(root, true));
}}

function init() {{
  renderSlideList();
  if (svgs.length > 0) showSlide(0);
  updateButtons();
}}

function renderSlideList() {{
  const list = document.getElementById('slideList');
  list.textContent = '';
  svgs.forEach(function (svg, i) {{
    const thumb = document.createElement('div');
    thumb.className = 'slide-thumb' + (i === currentSlide ? ' active' : '');
    thumb.addEventListener('click', function () {{ showSlide(i); }});
    const num = document.createElement('div');
    num.className = 'slide-num';
    num.textContent = '第 ' + (i + 1) + ' 页';
    thumb.appendChild(num);
    setSafeSvg(thumb, svg);
    list.appendChild(thumb);
  }});
}}

function showSlide(index) {{
  if (index < 0 || index >= svgs.length) return;
  currentSlide = index;
  setSafeSvg(document.getElementById('preview'), svgs[index]);
  document.getElementById('codeEditor').value = svgs[index];
  document.getElementById('pageInfo').textContent = `第 ${{index + 1}} 页 / 共 ${{svgs.length}} 页`;
  renderSlideList();
  updateButtons();
  document.getElementById('statusText').textContent = `正在编辑第 ${{index + 1}} 页`;
}}

function updateButtons() {{
  document.getElementById('btnPrev').disabled = currentSlide === 0;
  document.getElementById('btnNext').disabled = currentSlide === svgs.length - 1;
}}

function prevSlide() {{ showSlide(currentSlide - 1); }}
function nextSlide() {{ showSlide(currentSlide + 1); }}

function applyChanges() {{
  const code = document.getElementById('codeEditor').value;
  if (!code.trim()) return;

  // 基本验证
  if (!code.includes('<svg')) {{
    alert('SVG 代码必须包含 <svg> 标签');
    return;
  }}

  svgs[currentSlide] = code;
  modified[currentSlide] = true;
  setSafeSvg(document.getElementById('preview'), code);
  renderSlideList();
  document.getElementById('saveStatus').className = 'modified';
  document.getElementById('saveStatus').textContent = '● 已修改（未保存）';
  document.getElementById('statusText').textContent = `第 ${{currentSlide + 1}} 页已更新`;
}}

// 从 localStorage/sessionStorage 获取 auth token
function getAuthToken() {{
  // AgenticOS 使用 auth_token 作为 key
  for (const storage of [localStorage, sessionStorage]) {{
    const val = storage.getItem('auth_token');
    if (val) return val;
  }}
  return '';
}}

async function saveAll() {{
  const modifiedSlides = Object.keys(modified);
  if (modifiedSlides.length === 0) {{
    alert('没有需要保存的修改');
    return;
  }}

  document.getElementById('statusText').textContent = '正在保存...';
  const token = getAuthToken();

  try {{
    const response = await fetch(`/api/v1/agent/ppt/${{artifactId}}/update-slides`, {{
      method: 'POST',
      headers: {{
        'Content-Type': 'application/json',
        'Authorization': `Bearer ${{token}}`,
      }},
      body: JSON.stringify({{ svgs: svgs }}),
    }});

    if (response.ok) {{
      modified = {{}};
      document.getElementById('saveStatus').className = 'saved';
      document.getElementById('saveStatus').textContent = '● 已保存';
      document.getElementById('statusText').textContent = `已保存 ${{modifiedSlides.length}} 页修改`;
    }} else {{
      const err = await response.text();
      alert('保存失败: ' + err);
    }}
  }} catch (e) {{
    alert('保存失败: ' + e.message);
  }}
}}

function formatCode() {{
  const textarea = document.getElementById('codeEditor');
  let code = textarea.value;
  // 简单的格式化：在 > 后换行（正则空白与换行转义在 Python 源里双写）
  code = code.replace(/>\\s*</g, '>\\n<');
  textarea.value = code;
}}

// 快捷键
document.addEventListener('keydown', function(e) {{
  if (e.ctrlKey && e.key === 's') {{
    e.preventDefault();
    applyChanges();
  }}
  if (e.ctrlKey && e.shiftKey && e.key === 'S') {{
    e.preventDefault();
    saveAll();
  }}
}});

// 实时预览（延迟更新）
let previewTimer = null;
document.getElementById('codeEditor').addEventListener('input', function() {{
  if (previewTimer) clearTimeout(previewTimer);
  previewTimer = setTimeout(() => {{
    const code = this.value;
    if (code.includes('<svg')) {{
      setSafeSvg(document.getElementById('preview'), code);
    }}
  }}, 500);
}});

init();
</script>
</body>
</html>"""
    return Response(
        content=html,
        media_type="text/html; charset=utf-8",
        headers={
            "Content-Security-Policy": (
                "default-src 'none'; script-src 'unsafe-inline'; "
                "style-src 'unsafe-inline'; img-src data:; connect-src 'none'; "
                "frame-ancestors 'none'; base-uri 'none'"
            ),
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/ppt/{artifact_id}/update-slides", summary="更新 PPT 幻灯片")
async def update_ppt_slides(
    artifact_id: str,
    request: dict[str, Any],
    current_user: UserModel = Depends(get_current_user),
    agent_service: AgentService = Depends(get_agent_service),
) -> dict[str, str]:
    """Update SVG slides for a PPT artifact."""
    from app.db.models import PptArtifactModel

    try:
        await agent_service._ensure_record_owner(artifact_id, PptArtifactModel, current_user)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    svgs = request.get("svgs", [])
    if not svgs:
        raise HTTPException(status_code=400, detail="未提供任何幻灯片内容")

    try:
        from app.services.ppt_artifact_service import sanitize_svg_xml

        # 清理 SVG
        cleaned_svgs = [sanitize_svg_xml(svg) for svg in svgs]

        # 获取主题
        artifact = await agent_service.ppt_artifacts.get(artifact_id)
        deck = json.loads(artifact.get("deck_json", "{}")) if artifact else {}
        theme_name = deck.get("theme", "apple")

        # 更新数据库
        await agent_service.ppt_artifacts.update_svgs(artifact_id, cleaned_svgs, theme_name)

        return {"status": "ok", "slides_updated": len(cleaned_svgs)}
    except HTTPException:
        raise
    except Exception as exc:
        _logger.exception("Update PPT slides failed for artifact=%s", artifact_id, exc_info=exc)
        raise HTTPException(status_code=500, detail="更新幻灯片失败") from exc


@router.post("/ppt/export", summary="导出 PPT 制品为原生 .pptx 文件")
async def export_pptx(
    request: PptExportRequest,
    current_user: UserModel = Depends(require_perm("artifact:download")),
    agent_service: AgentService = Depends(get_agent_service),
) -> Response:
    try:
        pptx_bytes = await agent_service.export_pptx(
            artifact_id=request.artifact_id,
            canvas_format=request.canvas_format,
            theme=request.theme,
            use_native_shapes=request.use_native_shapes,
            use_compat_mode=request.use_compat_mode,
            transition=request.transition,
            animation=request.animation,
            enable_notes=request.enable_notes,
            current_user=current_user,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(
        content=pptx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        headers={"Content-Disposition": "attachment; filename=export.pptx"},
    )


def _inject_svg_preview_style(svg_content: str, css: str, *, scope_class: bool = True) -> str:
    """把 <style> 插到 SVG **开标签之后**（合法子节点），可选加作用域 class。

    不能直接 ``replace("<svg", f"<svg>{css}")`` —— 那会把 style 插进标签内部
    （attributes 之前），产出非法标记。这里用正则定位开标签的 ``>``。
    """
    import re as _re

    m = _re.match(r"<svg\b[^>]*>", svg_content, _re.S)
    if not m or m.group(0).endswith("/>"):
        return svg_content
    open_tag = m.group(0)
    if scope_class and "ppt-live-slide" not in open_tag:
        open_tag = open_tag.replace("<svg", '<svg class="ppt-live-slide"', 1)
    return svg_content[: m.start()] + open_tag + css + svg_content[m.end():]


def _enrich_preview_slides(
    raw: list[tuple[int, str, float]],
) -> list[tuple[int, str, float]]:
    """实时预览的幻灯片加工：内嵌图标 + 注入真实主题变量。

    与最终成品 ``prepare_svg_preview`` 同一套语义：模型写的 ``var(--bg)``
    等主题变量必须能在浏览器里解析，否则 CSS 变量未定义 = fill 黑，
    整页黑屏（用户报「实时预览跟真实的不一致」的根因）。

    变量作用域限定在幻灯片根节点（class=ppt-live-slide）：主题 token 里有
    ``--border`` / ``--surface`` 等与平台 UI 同名的变量，注入 ``:root`` 会
    污染整个页面。

    任何一步失败都退回原文，不影响预览接口可用性。
    """
    if not raw:
        return raw
    try:
        from app.core.data_path import DATA_DIR as _DATA_DIR
        from app.services.ppt_artifact_service import _detect_theme_name_from_svg
        from app.services.ppt.theme_token_resolver import load_theme_tokens

        theme_name = _detect_theme_name_from_svg([s for _, s, _ in raw])
        tokens = load_theme_tokens(theme_name) or load_theme_tokens("apple")
        token_css = ""
        if tokens:
            token_lines = "".join(f"{k}:{v};" for k, v in sorted(tokens.items()))
            token_css = f"<style>.ppt-live-slide{{{token_lines}}}</style>"

        enriched: list[tuple[int, str, float]] = []
        for num, svg_content, mtime in raw:
            try:
                from app.services.ppt.svg_finalize.embed_icons import process_svg_string

                svg_content, _ = process_svg_string(svg_content, _DATA_DIR / "icons")
            except Exception:  # noqa: BLE001 —— 图标内嵌失败不影响预览
                pass
            if token_css:
                svg_content = _inject_svg_preview_style(svg_content, token_css)
            elif '--bg:' not in svg_content and 'var(--' not in svg_content:
                # 完全没有主题信息（早期格式/手工丢进来的裸 SVG）：给兜底色
                fallback = (
                    "<style>:root{--bg:#fff;--bg-soft:#f8fafc;--text-1:#0f172a;"
                    "--accent:#2563eb;}</style>"
                )
                svg_content = _inject_svg_preview_style(
                    svg_content, fallback, scope_class=False,
                )
            enriched.append((num, svg_content, mtime))
        return enriched
    except Exception:  # noqa: BLE001 —— 主题解析失败时按原文返回
        return raw


@router.get("/ppt/slides/{session_id}")
async def get_ppt_slides(
    session_id: str,
    current_user: UserModel = Depends(get_current_user),
    agent_service: AgentService = Depends(get_agent_service),
):
    """Return SVG content of all slides for a session. Used for real-time preview."""
    import re

    # 会话归属校验：非本人（且非管理员）不得读取该会话的幻灯片
    try:
        await agent_service.ensure_session_access(
            AgentStreamRequest(message="ppt_slides", session_id=session_id), current_user
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    # 幻灯片目录由会话工作区确定性算出：<workspaces>/u<uid>/s<sid>/slides
    from app.core.data_path import slides_dir as _slides_dir_for

    slides_dir = _slides_dir_for(current_user.id, session_id)

    if not slides_dir.exists():
        return {"slides": []}

    # 读全部幻灯片原文（主题解析与图标内嵌在收集完后统一做）
    raw: list[tuple[int, str, float]] = []
    for svg_file in sorted(slides_dir.glob("slide_*.svg")):
        match = re.search(r'slide_(\d+)', svg_file.name)
        if not match:
            continue
        num = int(match.group(1))
        svg_content = await asyncio.to_thread(svg_file.read_text, encoding="utf-8")
        mtime = await asyncio.to_thread(lambda f=svg_file: f.stat().st_mtime)
        raw.append((num, svg_content, mtime))

    raw = _enrich_preview_slides(raw)

    slides = [
        {"num": num, "svg": svg_content, "updated_at": int(mtime * 1000)}
        for num, svg_content, mtime in raw
    ]
    return {"slides": sorted(slides, key=lambda s: s["num"])}


@router.get("/ppt/themes", summary="获取可用的 PPT 主题列表")
async def list_ppt_themes() -> list[dict[str, str]]:
    """返回所有可用的 PPT 主题名称、显示名称与 WCAG 对比度等级。

    对比度等级来自正文/背景等固定组合的审计（AA / AAA / AA-Large）——
    前端主题选择器可据此展示无障碍徽章，生成侧可把低于 AA 的主题排后。
    """
    from app.services.ppt.contrast import audit_theme_tokens
    from app.services.ppt.theme_token_resolver import list_available_themes, load_theme_tokens

    themes = []
    for name in list_available_themes():
        tokens = load_theme_tokens(name)
        # 从 tokens 中提取主色作为预览色
        primary_color = tokens.get("--accent", "#2563eb")
        bg_color = tokens.get("--bg", "#ffffff")
        text_color = tokens.get("--text-1", "#0f172a")
        try:
            audit = audit_theme_tokens(tokens)
            grade = "FAIL" if not audit["pass"] else min(
                (p["grade"] for p in audit["pairs"]),
                key=lambda g: {"AAA": 0, "AA": 1, "AA-Large": 2, "FAIL": 3}[g],
            )
        except Exception:  # noqa: BLE001 —— 审计失败不阻塞主题列表
            grade = None
        themes.append({
            "name": name,
            "primary_color": primary_color,
            "bg_color": bg_color,
            "text_color": text_color,
            "contrast_grade": grade,
        })
    return themes


@router.get("/ppt/visual-styles", summary="获取可用的 PPT 视觉风格列表")
async def list_ppt_visual_styles() -> list[dict[str, Any]]:
    """返回 18 种视觉风格（与配色主题正交）。

    **为什么单独一层**：主题（/ppt/themes）只管色值 / 字体族 / 圆角 / 阴影；
    视觉风格管形状语言、装饰密度、留白节奏、纹理层次。用户此前切主题只看到
    颜色变化，觉得"样式没变"—— 因为本地没有风格这一层。

    两侧组合使用：`github` 配色 × `swiss-minimal` 风格 = 瑞士极简的 GitHub 风。
    """
    from app.services.ppt.visual_styles_data import list_styles

    return list_styles()


@router.get("/ppt/visual-styles/{style_id}", summary="获取单个视觉风格的完整规则")
async def get_ppt_visual_style(style_id: str) -> dict[str, Any]:
    """返回一种风格的完整规则（形状/字体/配色纪律/纹理），供前端展示详情。"""
    from app.services.ppt.visual_styles_data import get_style

    style = get_style(style_id)
    if style is None:
        raise HTTPException(status_code=404, detail=f"未知的视觉风格: {style_id}")
    return style


@router.post("/ppt/{artifact_id}/retheme", summary="切换 PPT 主题并重新渲染预览")
async def retheme_ppt(
    artifact_id: str,
    request: dict[str, str],
    current_user: UserModel = Depends(get_current_user),
    agent_service: AgentService = Depends(get_agent_service),
) -> dict[str, Any]:
    """切换指定 PPT 制品的主题，返回更新后的预览 HTML。

    请求体: {"theme": "主题名称"}
    """
    from app.db.models import PptArtifactModel
    from app.services.ppt_artifact_service import PptArtifactService
    from app.services.ppt.theme_token_resolver import list_available_themes

    # 归属校验：仅资源所有者（或管理员）可切换主题
    try:
        await agent_service._ensure_record_owner(artifact_id, PptArtifactModel, current_user)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    new_theme = request.get("theme", "")
    if not new_theme:
        raise HTTPException(status_code=400, detail="theme 不能为空")

    available = list_available_themes()
    if new_theme not in available:
        raise HTTPException(
            status_code=400,
            detail=f"主题 '{new_theme}' 不存在。可用主题: {', '.join(available)}"
        )

    service = PptArtifactService()
    result = await service.retheme(artifact_id, new_theme)

    if result is None:
        raise HTTPException(status_code=404, detail="PPT 制品不存在或无法切换主题")

    return result


@router.post("/sessions/{session_id}/user-input", summary="提交用户输入（集成接口所需参数）")
async def submit_user_input(
    session_id: str,
    request: dict[str, object],
    current_user: UserModel = Depends(get_current_user),
    agent_service: AgentService = Depends(get_agent_service),
) -> dict[str, object]:
    """集成接口需要用户输入参数时，前端调用此接口提交用户填写的内容。"""
    return await agent_service.submit_user_input(session_id, request, current_user)


@router.post("/sessions/{session_id}/api-approval", summary="提交集成接口审批决定")
async def submit_api_approval(
    session_id: str,
    request: dict[str, object],
    current_user: UserModel = Depends(get_current_user),
    agent_service: AgentService = Depends(get_agent_service),
) -> dict[str, object]:
    """集成接口需要审批时，前端调用此接口提交审批决定。

    request.body:
      - approved: bool — 是否批准
      - allow_all: bool — 是否本次会话全部允许该系统
    """
    from app.services.external_system_service import ApprovalBlocker

    # 会话归属校验：非本人（且非管理员）不得替他人会话做审批决定
    try:
        await agent_service.ensure_session_access(
            AgentStreamRequest(message="api_approval", session_id=session_id), current_user
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    approved = bool(request.get("approved", False))
    allow_all = bool(request.get("allow_all", False))
    await ApprovalBlocker.resolve(session_id, {"approved": approved, "allow_all": allow_all})
    return {"status": "ok", "session_id": session_id, "approved": approved, "allow_all": allow_all}
