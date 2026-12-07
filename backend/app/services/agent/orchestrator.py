"""StreamOrchestrator：stream_chat 的 SSE 编排主循环、事件泵、keepalive、队列 fan-out。

从原 ``app/services/agent_service.py`` 整段搬移（TECH-DEBT-2026-09 拆分）：
- stream_chat 主循环（runtime/approval/user_input/api_approval 四路事件泵 + keepalive）
- 事件映射（_map_agent_event 及 tool payload 构建）
- usage 记录 / 会话消息持久化 / 会话限额归一化

本类为 Mixin：由 ``service.AgentService`` 组合继承，依赖宿主提供的属性
（self.settings / self.storage / self.approval_manager / self.ppt_artifacts /
self._agents / self._get_agent / self._get_display_name_map，以及
factory / artifacts / prompts 模块注入的方法）。

跨模块上下文：``_current_session_id`` contextvar 仍定义在
``app/services/agent_service.py``（兼容层），此处以函数级导入设置，
避免包与兼容层之间的模块级循环导入。
"""

import asyncio
import base64
import contextlib
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator

from app.services.agent.native.types import AgentEvent

from app.core.data_path import (
    get_current_website_dir,
    restore_website_dir_for_session,
    set_current_response_mode,
    set_current_session_id as set_data_session_id,
    set_current_user_id,
)
from app.db.models import AgentUsageEventModel, UserModel
from app.schemas.agent import RESPONSE_MODES, AgentStreamRequest
from app.services.external_system_service import (
    ApprovalBlocker,
    set_ext_user_id,
    _current_session_id as ext_session_id_ctx,
)
from app.services.interactions import KIND_EVENTS, get_interaction_broker
from app.services.llm_gate import get_llm_gate
from app.services.session_storage import dump_json, message_signature
from app.tools.email_tools import set_current_session_id as set_email_session_id
from app.services.agent.factory import _REJECTED_TOOL_NAME

# 图片附件直接进多模态消息（不再走 file_to_md 的间接路线）。
# 上限依据：主流网关单请求 20MB、本服务请求体 32MB；base64 约膨胀 1.37 倍。
_IMAGE_EXTS = frozenset({"png", "jpg", "jpeg", "gif", "webp", "bmp"})
_IMAGE_MEDIA_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
    "bmp": "image/bmp",
}
_MAX_IMAGE_BYTES = 8 * 1024 * 1024
_MAX_IMAGES_PER_TURN = 4

_logger = logging.getLogger("agent")


def _read_image_data_url(file_path: str, ext: str) -> tuple[str | None, str | None]:
    """同步读取单张图片并编码成 data URL（在线程里调用，别堵事件循环）。

    返回 ``(data_url, skip_reason)``：成功时 ``data_url`` 非空；失败/超限时
    ``skip_reason`` 是给用户的说明（不含文件名，文件名由调用方拼）。
    """
    try:
        raw = Path(file_path).read_bytes()
    except OSError as exc:
        return None, f"读取失败：{exc}"
    if len(raw) > _MAX_IMAGE_BYTES:
        return None, "超过 8MB"
    media = _IMAGE_MEDIA_TYPES.get(ext, "image/png")
    return f"data:{media};base64,{base64.b64encode(raw).decode('ascii')}", None


# M6-A8：LLM mock 模式的固定响应。usage 数字是写死的常量而非真实计费数据，
# 压测只关心吞吐与延迟口径，不解读 token 数（README 有明确说明）。
_LLM_MOCK_RESPONSE = "mock response"
_LLM_MOCK_INPUT_TOKENS = 10
_LLM_MOCK_OUTPUT_TOKENS = 5
_LLM_MOCK_LATENCY_MS = 5


def _messages_after(messages: list, existing: list[str]) -> list:
    """返回内存消息里尚未落库的那一段（按内容指纹对齐，而非按条数）。

    算法：在内存消息序列里**搜索**已落库指纹序列，取最后一次完整命中的
    结束位置，其后的消息视为新增。

    为什么不是「库里有 N 条就取 messages[N:]」：审批中断重试会让内存里的
    消息列表与库里的失去前缀对应关系（工具调用回填会重写 assistant 消息、
    thinking 消息会被重写），按条数切会错位。错位的后果是重复落库或漏落库，
    而重复的 tool 消息会让上游 LLM 永久拒绝该会话的后续请求。

    为什么用「搜索」而不是逐位置比对：错位后位置全乱，逐位置比对会在第一处
    不匹配就永久失配。搜索能跳过被重写的头部，从中间重新对上。
    """
    if not existing:
        return list(messages)

    signatures = [message_signature(m) for m in messages]
    end = -1  # 已落库消息在内存中的结束下标（含）
    search_from = 0
    for sig in existing:
        found = -1
        for index in range(search_from, len(signatures)):
            if signatures[index] == sig:
                found = index
                break
        if found < 0:
            # 这条在内存里找不到：跳过它继续找后面的。上下文里的 assistant
            # 消息可能被重写（正文从空变成有内容），但紧随其后的 tool 结果
            # 带着不变的 tool_call_id，仍能对齐 —— 一步失配就整体放弃会把
            # 已落库的工具结果重复写出去，那正是我们要避免的。
            continue
        end = found
        search_from = found + 1
    return list(messages[end + 1:])


@dataclass
class _RunState:
    """stream_chat 单次 run 的可变累计状态（pump 与 done 处理器共享）。

    从 stream_chat 的局部变量收敛而来 —— 抽出处理器后这些状态需要跨方法
    读写，显式对象比 nonlocal 链条更清楚。
    """

    # 逐帧追加正文用 list，避免 str += 在长输出（网站/PPT 代码可达几十 KB）
    # 上产生 O(N²) 拷贝；collected_text 属性按需 join 并缓存，读侧无需改动。
    _text_parts: list[str] = field(default_factory=list)
    _text_cache: str = ""
    saw_text_delta: bool = False
    tool_names: list[str] = field(default_factory=list)
    usage_recorded: bool = False
    turn_total_tokens: int = 0

    @property
    def collected_text(self) -> str:
        if len(self._text_parts) != getattr(self, "_text_parts_len", 0):
            self._text_cache = "".join(self._text_parts)
            self._text_parts_len = len(self._text_parts)
        return self._text_cache

    def append_text(self, text: str) -> None:
        if text:
            self._text_parts.append(text)


class StreamOrchestrator:
    """SSE 流编排器（Mixin，由 AgentService 组合继承）。"""

    @staticmethod
    def restore_session_identity(request, stored: dict[str, Any] | None) -> None:
        """从会话记录恢复身份，并锁定智能体（一经确定不可改）。

        抽成纯函数便于回归：既有会话必须沿用绑定的 profile / response_mode，
        忽略请求里不同的值 —— 否则前端带着默认「通用助手」进已有网站会话
        会把会话悄悄改成通用助手，工具集与提示词全变。
        """
        if not stored:
            return
        meta = stored.get("metadata") or {}
        stored_id = meta.get("agent_profile_id")
        if isinstance(stored_id, int) and stored_id > 0:
            request.agent_profile_id = stored_id
        stored_mode = meta.get("response_mode")
        # 白名单必须覆盖全部响应模式：此前写死 4 种，导致 office / bigdata
        # 会话刷新后静默降级成 general，工具集随之丢失。
        if isinstance(stored_mode, str) and stored_mode in RESPONSE_MODES:
            request.response_mode = stored_mode

    def _build_tool_call_payload(self, event: AgentEvent) -> dict[str, Any]:
        # 优先使用事件中的 display_name，否则从 TOOL_CATALOG 查找中文名
        tool_name = event.data.get("tool_name") or ""
        # 拒绝工具显示原始工具名 + "已拒绝"
        if tool_name == _REJECTED_TOOL_NAME:
            original = event.data.get("args", {}).get("original_tool", "") if isinstance(event.data.get("args"), dict) else ""
            display_name = f"{self._get_display_name_map().get(original, original) or '工具'}（已拒绝）"
        else:
            display_name = (
                event.data.get("display_name")
                or self._get_display_name_map().get(tool_name)
                or tool_name
                or "工具调用"
            )
        payload = {
            "id": event.data.get("tool_call_id"),
            "function": {
                "name": display_name,
                "arguments": event.data.get("args") or {},
            },
        }
        for source_key, target_key in (
            ("side_effect", "side_effect"),
            ("requires_approval", "requires_approval"),
        ):
            value = event.data.get(source_key)
            if isinstance(value, bool):
                payload[target_key] = value
        return payload

    def _build_tool_result_payload(
        self,
        event: AgentEvent,
        *,
        status: str,
        result: str | None,
    ) -> dict[str, Any]:
        tool_name = event.data.get("tool_name") or ""
        display_name = (
            event.data.get("display_name")
            or self._get_display_name_map().get(tool_name)
            or tool_name
            or "工具调用"
        )
        payload = {
            "tool_call_id": event.data.get("tool_call_id"),
            "name": display_name,
            "status": status,
            "result": result,
        }
        error_type = event.data.get("error_type")
        if isinstance(error_type, str) and error_type:
            payload["error_type"] = error_type
        payload.update(StreamOrchestrator._extract_tool_output_metadata(result))
        return payload

    @staticmethod
    def _extract_tool_output_metadata(output: str | None) -> dict[str, Any]:
        if not output:
            return {}
        try:
            payload = json.loads(output)
        except json.JSONDecodeError:
            return {}
        if not isinstance(payload, dict):
            return {}

        metadata: dict[str, Any] = {}
        error = payload.get("error")
        if isinstance(error, dict):
            error_type = error.get("type")
            if isinstance(error_type, str) and error_type:
                metadata["error_type"] = error_type

        for key in ("tool_executed", "retryable", "instruction"):
            value = payload.get(key)
            if value is not None:
                metadata[key] = value

        attempts = payload.get("attempts")
        if isinstance(attempts, int):
            metadata["attempts"] = attempts

        return metadata

    @staticmethod
    def _status_from_tool_output(output: str | None) -> str:
        """工具输出的成功/失败判定（§8.9：**委托**给引擎的单一实现）。

        此前这里是第二份实现，且口径与 `engine._parse_tool_status` **不同**：
        - 引擎版：`ok:false` + 英文文本标记（`error invoking tool` 等）
        - 这里：只有 `ok:false`

        后果：LangGraph ToolNode 抛出的纯文本校验错误，走引擎路径判 error、
        走这里判 success —— 同一次失败在实时流与落库/历史里状态不一致。

        现在统一委托，引擎那边已有结构化 `ToolMessage.status` 优先逻辑。
        """
        from app.services.agent.langgraph_engine.engine import LangGraphAgent

        return LangGraphAgent._parse_tool_status(output)

    async def _load_session_if_needed(self, agent: Any, request: AgentStreamRequest) -> None:
        if not request.session_id or not hasattr(agent, "_sessions"):
            return
        sessions = getattr(agent, "_sessions")
        if request.session_id in sessions:
            return
        # 首次把会话载入内存时限制历史长度（§5.2）：聊了 500 轮的大会话
        # 不必把整段历史一次性搬进内存 —— 上下文压缩本来就只保留最近
        # 若干轮，最早一条 system 与首条 user 由 load() 内部保留。
        # 取 4× keep_recent_turns，给压缩器留出足够的重算余量。
        _tail = max(40, int(getattr(self.settings, "context_keep_recent_turns", 6) or 6) * 4)
        loaded = await self.storage.load(request.session_id, tail=_tail)
        if loaded is not None:
            sessions[request.session_id] = loaded

    def _context_usage_payload(self, session) -> dict[str, Any]:
        """算出当前上下文占用与窗口上限。

        估算方式与压缩中间件一致（中文按字符数、非中文按 4 字符/token），
        这样「客户端看到的占用」和「触发压缩的占用」是同一个数 ——
        否则会出现「客户端显示还有 50% 余量，实际已经压缩过」的错位。
        """
        try:
            from app.core.config import get_settings

            settings = get_settings()
            window = max(1, settings.context_window_tokens)

            messages = []
            context = getattr(session, "context", None)
            if context is not None:
                messages = getattr(context, "_messages", []) or []

            # 必须与 wuwei ContextCompressionMiddleware._estimate_tokens
            # 完全同算法，否则会出现「客户端显示还有 50% 余量，实际已压缩过」
            # 的错位。
            #
            # wuwei 的算法：中文 1.5 tokens/字，其他 0.3 tokens/字符，
            # 且 tool_calls 的字符串长度也计入非中文字符数。
            cjk = 0
            other = 0
            for msg in messages:
                content = getattr(msg, "content", "") or ""
                if not isinstance(content, str):
                    content = str(content)
                for ch in content:
                    if "\u4e00" <= ch <= "\u9fff":
                        cjk += 1
                    else:
                        other += 1
                tool_calls = getattr(msg, "tool_calls", None)
                if tool_calls:
                    for tc in tool_calls:
                        other += len(str(tc))
            used = int(cjk * 1.5 + other * 0.3)

            return {
                "context_tokens": used,
                "context_window": window,
                "context_used_ratio": round(min(1.0, used / window), 4),
                "context_message_count": len(messages),
                "context_compressed": bool(getattr(session, "summary", None)),
            }
        except Exception:  # noqa: BLE001 —— 诊断信息算不出来不该影响主流程
            _logger.debug("context usage calc failed", exc_info=True)
            return {}

    async def _persist_session_messages(self, session) -> None:
        """Persist session.context messages to DB.
        wuwei AgentSession only stores messages in memory."""
        try:
            context = getattr(session, "context", None)
            if context is None:
                _logger.warning(f"No context found for session {session.session_id}")
                return
            messages = getattr(context, "_messages", [])
            if not messages:
                return

            # system prompt 已作为独立列存在 agent_sessions.system_prompt 里，
            # 且每轮由 engine 用当前 profile 重算 —— 不要把它当普通消息落库。
            # 否则重启时 load() 先 reset() 建一条 system，再追加库里的 system，
            # 出现两条 system（旧提示词仍留在上下文里）。
            messages = [m for m in messages if getattr(m, "role", None) != "system"]
            if not messages:
                return

            # 不能用「条数差」来定位新增消息的起点。审批中断后重试时，
            # wuwei 会把上下文里的 assistant 消息重新拼装（工具调用回填、
            # thinking 消息重写），内存消息列表与库里的不再是一一对应的前缀
            # 关系。此时按条数切片会把已有消息当成新的重复写进去，或者漏掉
            # 前半段只写后半段。
            #
            # 重复写入的代价很实在：库里一旦出现两条 tool_call_id 相同的
            # tool 消息，后续每次请求上游 LLM 都会以
            # 「Messages with role 'tool' must be a response to a preceding
            # message with 'tool_calls'」被拒（DeepSeek / OpenAI 兼容层都如此），
            # 表现为会话里所有后续回复全空。
            #
            # 所以改为按消息指纹从头部对齐：逐条比对内存与库里的指纹，
            # 找到最后一个匹配位置，其后的才视为新增。
            existing = await self.storage.load_message_signatures(session.session_id)
            pending = _messages_after(messages, existing)
            if not pending:
                return

            # 把本次 run 生成的 A2UI 界面挂到最后一条助手消息上。
            # AIMessage 有 metadata 字段，会随 model_dump_json 一起入库，
            # 前端重载会话时就能把界面渲染回来。
            a2ui_msgs = None
            try:
                from app.services.a2ui import accumulated as _a2ui_accumulated

                a2ui_msgs = _a2ui_accumulated(session.session_id) or None
            except Exception:  # noqa: BLE001
                a2ui_msgs = None
            chart_msgs = None
            try:
                from app.services.chart_events import accumulated

                chart_msgs = accumulated(session.session_id) or None
            except Exception:  # noqa: BLE001
                chart_msgs = None
            if a2ui_msgs:
                for msg in reversed(pending):
                    if getattr(msg, "role", None) == "assistant":
                        meta = dict(getattr(msg, "metadata", None) or {})
                        prev = meta.get("a2ui")
                        meta["a2ui"] = (prev or []) + a2ui_msgs if isinstance(prev, list) else a2ui_msgs
                        try:
                            msg.metadata = meta
                        except Exception:  # noqa: BLE001
                            _logger.warning("attach a2ui metadata failed", exc_info=True)
                        break
                try:
                    from app.services.a2ui import clear_accumulated as _a2ui_clear

                    _a2ui_clear(session.session_id)
                except Exception:  # noqa: BLE001
                    pass
                _logger.info("attached %d a2ui messages to assistant message", len(a2ui_msgs))

            # 图表同样挂到 metadata.chart（前端重载会话时恢复）
            if chart_msgs:
                for msg in reversed(pending):
                    if getattr(msg, "role", None) == "assistant":
                        meta = dict(getattr(msg, "metadata", None) or {})
                        prev = meta.get("chart")
                        meta["chart"] = (
                            (prev or []) + chart_msgs
                            if isinstance(prev, list) else chart_msgs
                        )
                        try:
                            msg.metadata = meta
                        except Exception:  # noqa: BLE001
                            _logger.warning("attach chart metadata failed", exc_info=True)
                        break
                from app.services.chart_events import clear_accumulated

                clear_accumulated(session.session_id)
                _logger.info("attached %d chart messages to assistant message", len(chart_msgs))

            # 产物（ppt / website / document / sheet）同样挂到 metadata.artifact。
            #
            # 此前 artifact 只存在于 SSE 的 artifact_ready 事件里，不落库 ——
            # 刷新会话后前端拿不到 artifact_id，表现为一串连锁故障：
            #   * 导出 PPTX 静默失败（handleExport 在无 artifact_id 时直接 return）
            #   * 主题切换无效（handleThemeChange 同样 early-return）
            #   * 侧边栏打开是裸 iframe（没有主题/导出/编辑按钮）
            # A2UI 与图表都走了「累积 → 挂 metadata → 前端恢复」这条路，产物
            # 缺了同一套，所以这里补齐，格式与它们保持一致（单对象，不是列表）。
            artifact_meta = None
            try:
                from app.services.artifact_events import accumulated as _artifact_accumulated

                artifact_meta = _artifact_accumulated(session.session_id) or None
            except Exception:  # noqa: BLE001
                artifact_meta = None
            if artifact_meta:
                for msg in reversed(pending):
                    if getattr(msg, "role", None) == "assistant":
                        meta = dict(getattr(msg, "metadata", None) or {})
                        # 同一轮可能有多类产物（极罕见），按 kind 合并成 dict
                        prev = meta.get("artifact")
                        merged = dict(prev) if isinstance(prev, dict) else {}
                        merged.update(artifact_meta)
                        meta["artifact"] = merged
                        try:
                            msg.metadata = meta
                        except Exception:  # noqa: BLE001
                            _logger.warning("attach artifact metadata failed", exc_info=True)
                        break
                try:
                    from app.services.artifact_events import clear_accumulated as _artifact_clear

                    _artifact_clear(session.session_id)
                except Exception:  # noqa: BLE001
                    pass
                _logger.info(
                    "attached artifact metadata to assistant message: kinds=%s",
                    sorted(artifact_meta.keys()),
                )
            count = await self.storage.append_messages_batch(session.session_id, pending)
            _logger.info(f"Persisted {count} messages for session {session.session_id}")
        except Exception as e:
            _logger.warning(f"Failed to persist messages for session {session.session_id}: {e}", exc_info=True)

    def _normalize_session_limits(
        self,
        session,
        *,
        response_mode: str,
        requested_max_steps: int | None,
        profile_max_steps: int | None = None,
    ) -> None:
        if requested_max_steps is not None:
            return
        effective = profile_max_steps or self.settings.agent_max_steps
        current_max_steps = getattr(session, "max_steps", self.settings.agent_max_steps)
        if current_max_steps < effective:
            session.max_steps = effective

    def _build_user_message(self, request: AgentStreamRequest) -> str:
        """Build the user message, describing attached files so the Agent can use tools to process them."""
        if not request.files:
            return request.message

        file_descriptions: list[str] = []
        for f in request.files:
            ext = f.filename.rsplit(".", 1)[-1].lower() if "." in f.filename else ""
            # 图片不走文件工具：内容直接进多模态消息（见 _build_user_input），
            # 这里不再描述路径，避免模型多此一举去 file_to_md 读二进制。
            if ext in _IMAGE_EXTS:
                continue
            # 优先给相对路径：文件工具以会话工作区为根，相对路径才解析得到。
            # 绝对路径（容器内 /app/...）既会暴露部署结构，也让 AI 误以为
            # 自己可以访问整个文件系统。
            path_for_ai = getattr(f, "rel_path", None) or f.file_path
            if ext in ("pptx", "ppt"):
                hint = f"PPTX 文件，用 convert_pptx_to_svg(file_path=\"{path_for_ai}\") 转换为 SVG 后编辑"
            else:
                hint = f"文档文件，用 file_to_md(path=\"{path_for_ai}\") 读取内容"
            file_descriptions.append(f"- **{f.filename}** → 路径 `{path_for_ai}` → {hint}")

        if not file_descriptions:
            return request.message

        # 注入段用 marker 包住：这是给模型看的上下文，不是用户说的话。
        # GET /messages 回显时用 strip_uploaded_files_hint 整段剥掉，
        # 否则用户刷新会话会看到工具指引（用 file_to_md 读取内容…）泄露在气泡里。
        from app.services.agent.prompts import UPLOADED_FILES_MARKER

        return (
            f"{UPLOADED_FILES_MARKER}\n"
            "## 📎 用户上传了以下文件\n\n"
            + "\n".join(file_descriptions)
            + f"\n{UPLOADED_FILES_MARKER}\n\n{request.message}"
        )

    async def _build_user_input(self, message: str, request: AgentStreamRequest) -> "str | Any":
        """构造发给 agent 的最终输入：纯文本 str，或带图片的 HumanMessage。

        图片附件不再走「路径描述 + file_to_md」的间接路线 —— 那条路线
        模型只能看到一个路径字符串，永远看不到图（用户报障：模型说
        「无法查看图片」）。这里直接把图片读成 data URL 塞进
        ``content_parts=[ImagePart(...)]``，wuwei 原生序列化为 OpenAI 的
        ``image_url`` 块，支持视觉的模型即可看图。

        约束：
        - 仅 png/jpg/jpeg/gif/webp/bmp；单张 ≤ 8MB（base64 后 ~11MB，
          低于主流网关 20MB 请求上限，也低于本服务 32MB 请求体上限）。
        - 每轮最多 4 张（主流网关的常见限制），超出部分降级为文本说明。
        - 读取失败的单张图片跳过（附文件名说明），不让一张坏图废掉整轮。
        """
        if not request.files:
            return message

        text = self._build_user_message(request)
        images: list[str] = []
        skipped: list[str] = []
        for f in request.files:
            ext = f.filename.rsplit(".", 1)[-1].lower() if "." in f.filename else ""
            if ext not in _IMAGE_EXTS:
                continue
            if len(images) >= _MAX_IMAGES_PER_TURN:
                skipped.append(f.filename)
                continue
            # 图片读盘 + base64 编码是同步 IO（单图 ≤8MB、最多 4 张），放线程跑。
            data_url, skip_reason = await asyncio.to_thread(
                _read_image_data_url, f.file_path, ext
            )
            if skip_reason is not None:
                skipped.append(f"{f.filename}（{skip_reason}）")
                continue
            images.append(data_url)

        if skipped:
            note = "、".join(skipped)
            text = f"{text}\n\n（以下图片未能随消息发送：{note}）" if text else (
                f"（部分图片未能发送：{note}）\n\n{request.message}"
            )

        if not images:
            return text


        from app.services.agent.native.types import HumanMessage, ImagePart

        return HumanMessage(content=text, content_parts=[ImagePart(url=url) for url in images])

    def _session_payload(self, session) -> dict[str, Any]:
        metadata = getattr(session, "metadata", {}) or {}
        return {
            "session_id": session.session_id,
            "user_id": metadata.get("user_id"),
            "summary": getattr(session, "summary", None),
            "metadata": metadata,
            "context_compressed": bool(getattr(session, "summary", None)),
            # 上下文用量：客户端据此判断「还能聊多久」。
            # 没有这三个数，客户端只能盲猜何时该开新会话。
            **self._context_usage_payload(session),
            "storage": "sqlalchemy",
            "last_usage": getattr(session, "last_usage", None),
            "last_latency_ms": getattr(session, "last_latency_ms", None),
            "last_llm_calls": getattr(session, "last_llm_calls", None),
        }

    def _drain_chart_events(self, session) -> list[dict[str, Any]]:
        """取走本轮累积的图表消息，转成 SSE 事件。

        与 A2UI 完全独立：图表是 ECharts option，不是组件树，
        走自己的 event 名（chart），前端独立渲染。
        """
        try:
            from app.services.chart_events import chart_events

            # 累积在 chart_events 模块内（按 session_id 索引）。
            # 不要挂 session 对象 —— AgentSession 是 Pydantic 模型，
            # 未知属性会落进 metadata 变成 dict，再 .extend() 就崩。
            return chart_events(session.session_id)
        except Exception:  # noqa: BLE001 -- 采集异常不该影响主流程
            _logger.warning("chart drain failed", exc_info=True)
            return []

    def _drain_a2ui_events(self, session) -> list[dict[str, Any]]:
        """取走本次 run 累积的 A2UI 界面消息，转成 SSE 事件列表。

        界面生成工具（render_ui / render_form）把消息塞进 contextvar 采集器，
        这里统一转成 ``a2ui`` 事件。空列表是常态 —— 大多数轮次不生成界面。
        """
        try:
            from app.services.a2ui import drain_pending

            messages = drain_pending()
        except Exception:  # noqa: BLE001 -- 采集器异常不该影响主流程
            _logger.warning("a2ui drain failed", exc_info=True)
            return []
        if not messages:
            return []

        # 累积到 session 上：这批界面要跟着助手消息一起落库，
        # 否则刷新页面就消失（前端只在内存里存着）。
        try:
            from app.services.a2ui import accumulate

            # 模块级累积（不挂 session —— Pydantic 模型会把未知属性
            # 塞进 metadata 变成 dict，再 extend 就崩）
            accumulate(session.session_id, messages)
        except Exception:  # noqa: BLE001 -- 累积失败不该影响下发
            _logger.warning("a2ui accumulate failed", exc_info=True)

        return [
            {
                "event": "a2ui",
                "data": {
                    "session_id": session.session_id,
                    "messages": messages,
                },
            }
        ]

    def _map_agent_event(self, event: AgentEvent, session) -> dict[str, Any] | None:
        # 运行预算（"第 N/M 步"）：wuwei 事件对象顶层已带 step，这里透出给前端
        step = getattr(event, "step", None)
        max_steps = getattr(session, "max_steps", None)
        budget = {
            **({"step": int(step)} if isinstance(step, int) else {}),
            **({"max_steps": int(max_steps)} if isinstance(max_steps, int) else {}),
        }

        if event.type == "text_delta":
            return {
                "event": "delta",
                "data": {
                    "session_id": session.session_id,
                    "content": event.data.get("content", ""),
                    **budget,
                },
            }

        if event.type == "reasoning_delta":
            return {
                "event": "reasoning_delta",
                "data": {
                    "session_id": session.session_id,
                    "content": event.data.get("content", ""),
                    **budget,
                },
            }

        if event.type == "tool_start":
            return {
                "event": "tool_calls",
                "data": {
                    "session_id": session.session_id,
                    "tool_calls": [self._build_tool_call_payload(event)],
                    **budget,
                },
            }

        if event.type == "tool_end":
            output = event.data.get("output")
            return {
                "event": "tool_results",
                "data": {
                    "session_id": session.session_id,
                    "tool_calls": [
                        self._build_tool_result_payload(
                            event,
                            status=self._status_from_tool_output(output),
                            result=output,
                        )
                    ],
                },
            }

        if event.type == "tool_error":
            return {
                "event": "tool_error",
                "data": {
                    "session_id": session.session_id,
                    "tool_call_id": event.data.get("tool_call_id"),
                    "tool_name": event.data.get("display_name") or event.data.get("tool_name") or "工具调用",
                    "message": event.data.get("message"),
                    "error_type": event.data.get("error_type"),
                },
            }

        if event.type == "done":
            return {
                "event": "done",
                "data": {
                    **self._session_payload(session),
                    "finish_reason": event.data.get("reason", "stop"),
                    "usage": event.data.get("usage"),
                    "latency_ms": event.data.get("latency_ms"),
                    "llm_calls": event.data.get("llm_calls"),
                },
            }

        if event.type == "error":
            if event.data.get("tool_call_id") or event.data.get("tool_name"):
                return {
                    "event": "tool_results",
                    "data": {
                        "session_id": session.session_id,
                        "tool_calls": [
                            self._build_tool_result_payload(
                                event,
                                status="error",
                                result=event.data.get("message"),
                            )
                        ],
                    },
                }

            return {
                "event": "error",
                "data": {
                    "session_id": session.session_id,
                    "message": event.data.get("message", "智能体执行失败。"),
                    "error_type": event.data.get("error_type"),
                    "usage": event.data.get("usage"),
                    "latency_ms": event.data.get("latency_ms"),
                    "llm_calls": event.data.get("llm_calls"),
                },
            }

        return None

    @staticmethod
    def _extract_usage_numbers(usage: Any) -> tuple[int, int, int]:
        if not isinstance(usage, dict):
            return 0, 0, 0

        input_tokens = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
        output_tokens = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
        total_tokens = int(usage.get("total_tokens") or input_tokens + output_tokens)
        return input_tokens, output_tokens, total_tokens

    @staticmethod
    def _estimate_tokens_from_text(text: str) -> int:
        """Rough token estimation when the LLM provider doesn't return usage in streaming mode."""
        if not text:
            return 0
        # ~4 chars per token for Latin, ~1.5 for CJK; use 3 as a balanced average
        return max(1, round(len(text) / 3))

    async def _record_usage_event(
        self,
        *,
        session,
        request: AgentStreamRequest,
        user: UserModel | None,
        event_data: dict[str, Any],
        tool_names: list[str],
        response_mode: str,
        agent_profile_id: int | None,
        collected_text: str = "",
        agent: Any | None = None,
    ) -> None:
        """写一行用量事件。

        **归属口径**：``user_id`` 是唯一归属 —— 谁发起的这次对话就算谁的。
        提供商 / 凭据 / 账号标签只作为审计列随行记录，不参与统计聚合。

        为什么不能按凭据归属：企业网关的账号是系统级共享池（见
        ``llm_providers/credentials.py``），一个号会被多人共用，按号聚合出来的
        token 数对任何单个用户都不成立。

        ``agent`` 用来读「这次实际走了哪条路由」：模型名必须取网关上的实际值，
        不能用 ``settings.openai_model`` 兜底 —— 那会把「切换提供商后用量库里
        记的还是旧模型名」这个错误固化下去。
        """
        from app.services.llm_providers.route import describe_route, resolve_model_name

        usage = event_data.get("usage") or getattr(session, "last_usage", None)
        input_tokens, output_tokens, total_tokens = self._extract_usage_numbers(usage)
        # 上游没回流 usage 时按字符数估，且必须打标：估算值和实际计费混在
        # 一张图里，统计就没人敢用了。
        estimated = total_tokens <= 0
        if estimated:
            estimated_output = self._estimate_tokens_from_text(collected_text)
            total_tokens = estimated_output
            output_tokens = estimated_output
        latency_ms = int(event_data.get("latency_ms") or getattr(session, "last_latency_ms", 0) or 0)
        llm_calls = int(event_data.get("llm_calls") or getattr(session, "last_llm_calls", 0) or 0)

        route = describe_route(agent)
        model_name = resolve_model_name(agent, fallback=event_data.get("model")) or self.settings.openai_model
        audit_fields = route.audit_fields()

        def _run():
            import time
            for attempt in range(3):
                try:
                    with self.storage.session_factory() as db:
                        db.add(
                            AgentUsageEventModel(
                                user_id=user.id if user is not None else None,
                                agent_profile_id=agent_profile_id,
                                session_id=session.session_id,
                                model_name=str(model_name),
                                response_mode=response_mode,
                                input_tokens=input_tokens,
                                output_tokens=output_tokens,
                                total_tokens=total_tokens,
                                llm_calls=llm_calls,
                                tool_calls=len(tool_names),
                                tool_names_json=dump_json(tool_names),
                                latency_ms=latency_ms,
                                tokens_estimated=estimated,
                                **audit_fields,
                            )
                        )
                        db.commit()
                    return
                except Exception as e:
                    if "database is locked" in str(e) and attempt < 2:
                        time.sleep(0.5 * (attempt + 1))
                        continue
                    raise
        await asyncio.to_thread(_run)

    # ── done 路径处理器 ──────────────────────────────────────────────
    #
    # stream_chat 的 pump 循环里，done/error 的收尾逻辑原本全部内联
    # （ppt 产物分支 ~80 行、通用分支 ~155 行），三个模式的 artifact 落地
    # 又是三段近乎相同的 try/snapshot/yield。抽到这里：
    #   - 每条收尾路径有名字、有独立测试面；
    #   - artifact 分支合并为 _finalize_artifact；
    #   - pump 循环只负责事件路由与 runtime_task 重建。

    @staticmethod
    def _ppt_quality_is_no_slides(errors: list[str] | None) -> bool:
        """质量门错误是否只是「没有幻灯片」——纯文字回答不是生成失败。"""
        if not errors:
            return True
        return all(
            ("幻灯片目录不存在" in err) or ("幻灯片不足" in err)
            for err in errors
        )

    @staticmethod
    def _last_assistant_text(session) -> str:
        """取会话上下文里最后一条有正文的 assistant 消息。

        PPT 模式不转发流式 text_delta（避免过程叙述刷屏），done 收尾时
        用它补发最终总结；纯文字回答也靠它显示，否则 PPT 模式下模型
        说的话全部不可见。
        """
        try:
            messages = session.context.get_messages()
        except Exception:  # noqa: BLE001 —— 诊断失败不影响主流程
            return ""
        # 只看最后一条 assistant：ReAct 的最终总结一定是最后一条；往前找
        # 会命中「让我先检查文件」这类过程叙述，PPT 模式下反而更吵。
        for message in reversed(messages):
            if getattr(message, "role", "") != "assistant":
                continue
            content = getattr(message, "content", "") or ""
            if isinstance(content, str):
                return content.strip()
            return ""
        return ""

    async def _handle_ppt_done(
        self,
        state: "_RunState",
        *,
        session,
        request: AgentStreamRequest,
        user: UserModel | None,
        agent,
        runtime_profile,
        event,
    ) -> AsyncIterator[dict[str, Any]]:
        """PPT 模式的 done 收尾：组装产物 / 质量门反馈 / usage / 事件映射。

        产物创建失败且确实没有幻灯片时按「纯文字回答」静默收尾，不报错。
        """
        _logger.info("ppt done: session=%s, creating artifact...", session.session_id)

        artifact = await self._create_ppt_artifact(session.session_id)
        _logger.info("ppt artifact result: session=%s, artifact=%s", session.session_id, "OK" if artifact else "None")
        # PPT 模式此前把**所有** text_delta 都拦掉（为了不展示过程叙述），
        # 连模型最后的总结也一起丢了：前端只剩一大段思考块，用户以为
        # 「思考后没有回复就停了」。这里在 done 收尾时补发最后一条有正文的
        # assistant 消息 —— 过程叙述仍然不展示，最终总结能看见。
        final_text = self._last_assistant_text(session)
        if artifact is not None:
            # 落库挂 metadata（artifact_ready 只是 SSE 事件，刷新后拿不回）
            self._record_artifact("ppt", artifact)
            yield {
                "event": "run_status",
                "data": {
                    "session_id": session.session_id,
                    "phase": "rendering_ppt",
                    "label": "正在渲染 PPT 预览",
                },
            }
            yield {
                "event": "artifact_ready",
                "data": artifact,
            }
            visible_text = final_text
        else:
            # 质量门失败，返回错误信息给用户（按 session 读取，避免跨会话串扰）
            quality_errors, quality_warnings = self.ppt_artifacts.get_quality_feedback(session.session_id)
            # 模型整轮没有调用保存工具 → 本轮就是普通文字回答，
            # 不属于"生成失败"。两种质量门文案都表示「没有幻灯片」：
            # 目录不存在、或目录在但不足 1 页（纯文字回答实测命中后者）。
            no_slides = self._ppt_quality_is_no_slides(quality_errors)
            if no_slides:
                _logger.info(
                    "ppt run produced no slides (text-only answer), session=%s",
                    session.session_id,
                )
                # 纯文字回答（例如用户只是问了个问题）同样要显示最终正文，
                # 否则 PPT 模式下所有文字回答都不可见。
                visible_text = final_text
            else:
                error_detail = "; ".join(quality_errors[:3])
                _logger.warning(
                    "ppt artifact creation failed: session=%s, errors=%s",
                    session.session_id, quality_errors,
                )
                visible_text = f"PPT 预览生成失败：{error_detail}"
        if visible_text:
            yield {
                "event": "delta",
                "data": {
                    "session_id": session.session_id,
                    "content": visible_text,
                },
            }
        yield {
            "event": "run_status",
            "data": {
                "session_id": session.session_id,
                "phase": "done",
                "label": "本轮回复已完成",
            },
        }
        usage_dict = event.data.get("usage") or getattr(session, "last_usage", None)
        _, _, total_tokens = self._extract_usage_numbers(usage_dict)
        if total_tokens > 0:
            state.turn_total_tokens = total_tokens
        if not state.usage_recorded:
            await self._record_usage_event(
                session=session,
                request=request,
                user=user,
                event_data=event.data,
                tool_names=state.tool_names,
                response_mode="ppt",
                agent_profile_id=runtime_profile.profile_id,
                collected_text=state.collected_text,
                agent=agent,
            )
            state.usage_recorded = True
        mapped = self._map_agent_event(event, session)
        if mapped is not None:
            yield mapped

    async def _finalize_artifact(self, create_coro, snapshot_fn, *, kind: str):
        """创建产物 → 快照版本 → 记录到产物通道 → 返回带 version 的 artifact dict。

        website / document / sheet 三个 done 分支原本是三段近乎相同的
        create + try-snapshot + yield，只差 create/snapshot 的参数与日志名。
        ``snapshot_fn`` 接收创建好的 artifact，返回 version（或 None）。

        产物要同时 ``artifact_events.record`` 一份：``artifact_ready`` 只是
        SSE 事件，不落库，刷新会话后前端读不到 artifactId（导出/主题/侧栏
        三个功能同时失效的根因，详见 ``artifact_events`` 模块说明）。
        """
        artifact = await create_coro
        if artifact is None:
            return None
        if snapshot_fn is not None:
            try:
                version = await snapshot_fn(artifact)
                if version:
                    artifact["version"] = version
            except Exception:
                _logger.exception("%s version snapshot failed", kind)
        self._record_artifact(kind, artifact)
        return artifact

    def _record_artifact(self, kind: str, artifact: dict[str, Any]) -> None:
        """把产物描述记进本轮的产物通道（供落库挂 metadata，刷新后可恢复）。"""
        try:
            from app.services import artifact_events

            session_id = artifact.get("session_id") or ""
            artifact_events.record(kind, artifact, session_id)
        except Exception:  # noqa: BLE001 -- 记录失败不该影响产物返回
            _logger.warning("record artifact failed (kind=%s)", kind, exc_info=True)

    async def _handle_done_event(
        self,
        state: "_RunState",
        *,
        session,
        request: AgentStreamRequest,
        user: UserModel | None,
        agent,
        runtime_profile,
        response_mode: str,
        website_mode: bool,
        document_mode: bool,
        sheet_mode: bool,
        event,
    ) -> AsyncIterator[dict[str, Any]]:
        """非 PPT 模式的 done 收尾：按模式落地产物 / 截断提示 / usage /
        事件映射 / A2UI 与图表通道。

        原先通用分支先 continue，导致 website_mode 分支与
        finish_reason=length 截断提示成为死代码 —— 合并时已纠正为统一路径。
        """
        finish_reason = str(event.data.get("reason") or "stop")
        usage_dict = event.data.get("usage") or getattr(session, "last_usage", None)
        _, _, total_tokens = self._extract_usage_numbers(usage_dict)
        if total_tokens > 0:
            state.turn_total_tokens = total_tokens

        if website_mode:
            from app.services.artifact_version_service import snapshot_website_version

            artifact = await self._finalize_artifact(
                self._create_website_artifact(session.session_id),
                lambda a: snapshot_website_version(
                    session.session_id,
                    a.get("preview_html") or "",
                    a.get("title") or "",
                    a.get("project_slug") or "",
                    a.get("stack") or "",
                ),
                kind="website",
            )
            if artifact is not None:
                yield {
                    "event": "run_status",
                    "data": {
                        "session_id": session.session_id,
                        "phase": "rendering_website",
                        "label": "正在渲染网站预览",
                    },
                }
                # 版本快照：项目目录是原地迭代的，这里把本轮产物
                # 存成快照，用户才能回看之前的每一版（快照已在 _finalize_artifact 完成）
                yield {
                    "event": "artifact_ready",
                    "data": artifact,
                }

        if document_mode:
            from app.services.artifact_version_service import snapshot_document_version

            artifact = await self._finalize_artifact(
                self._create_document_artifact(session.session_id),
                lambda a: snapshot_document_version(
                    session.session_id,
                    a.get("title") or "",
                    a.get("artifact_id") or "",
                ),
                kind="document",
            )
            if artifact is not None:
                yield {
                    "event": "artifact_ready",
                    "data": artifact,
                }

        if sheet_mode:
            from app.services.artifact_version_service import snapshot_sheet_version

            artifact = await self._finalize_artifact(
                self._create_sheet_artifact(session.session_id),
                lambda a: snapshot_sheet_version(
                    session.session_id,
                    a.get("title") or "",
                    # 产物字段是 snake_case 的 artifact_id（与 website 产物保持一致）
                    a.get("artifact_id") or "",
                ),
                kind="sheet",
            )
            if artifact is not None:
                yield {
                    "event": "artifact_ready",
                    "data": artifact,
                }

        # 非 ppt 模式（ppt 在上方已有分支 continue）：发 phase=done
        yield {
            "event": "run_status",
            "data": {
                "session_id": session.session_id,
                "phase": "done",
                "label": "本轮回复已完成",
            },
        }

        # 输出被截断时追加提示
        if finish_reason == "length":
            yield {
                "event": "delta",
                "data": {
                    "session_id": session.session_id,
                    "content": (
                        "\n\n---\n⚠️ **回复被截断**：模型输出已达到 token 上限，内容不完整。"
                        "你可以发送「继续」让模型接着输出，或精简需求后重新提问。"
                    ),
                },
            }
            _logger.warning(
                "Output truncated (finish_reason=length): session=%s tokens_used=%s",
                session.session_id,
                usage_dict,
            )

        if not state.usage_recorded:
            await self._record_usage_event(
                session=session,
                request=request,
                user=user,
                event_data=event.data,
                tool_names=state.tool_names,
                response_mode=response_mode,
                agent_profile_id=runtime_profile.profile_id,
                collected_text=state.collected_text,
                agent=agent,
            )
            state.usage_recorded = True

        mapped = self._map_agent_event(event, session)
        if mapped is not None:
            yield mapped
        # A2UI：界面生成工具（render_ui / render_form）的
        # 消息在这里推给前端。时机选在 tool_end 之后而不是
        # 整轮 done —— 界面是「即时可用的成品」，等整轮结束
        # 会让用户先读一大段文字再看到界面。
        for ui_event in self._drain_a2ui_events(session):
            yield ui_event
        # 图表是独立通道，与 A2UI 并列下发
        for chart_event in self._drain_chart_events(session):
            yield chart_event

    async def _note_error_usage(
        self,
        state: "_RunState",
        *,
        session,
        request: AgentStreamRequest,
        user: UserModel | None,
        agent,
        runtime_profile,
        response_mode: str,
        event,
    ) -> None:
        """error 事件的 usage 记账（每轮只记一次）。"""
        _logger.warning(
            "agent error event: session=%s error=%s tools=%s",
            session.session_id,
            event.data.get("message", "")[:200],
            state.tool_names,
        )
        await self._record_usage_event(
            session=session,
            request=request,
            user=user,
            event_data=event.data,
            tool_names=state.tool_names,
            response_mode=response_mode,
            agent_profile_id=runtime_profile.profile_id,
            collected_text=state.collected_text,
            agent=agent,
        )
        state.usage_recorded = True

    async def stream_chat(self, request: AgentStreamRequest, user: UserModel | None = None) -> AsyncIterator[dict[str, Any]]:
        # ── 匿名调用（公开聊天页 / 嵌入 widget）的硬边界 ──────────────────
        #
        # stream_chat 自身不做会话归属校验（依赖端点先调 ensure_session_access），
        # 而公开入口调用时传的是 user=None。若允许匿名请求携带 session_id，
        # _load_session_if_needed 会把**他人会话的全量历史**载入 agent（可诱导
        # 模型复述）、session 事件回传 metadata（含 user_email/user_name），
        # 并把消息写进受害者会话。
        #
        # 这里在编排层兜底：匿名请求只允许新建会话（session_id 由服务端签发后
        # 回传），不接受客户端任意指定。端点层还有一道同样的检查（早失败）。
        # 只拦**公开入口**（published_slug 非空）：它才是真正的匿名面。
        # 内部调用（测试 / 定时任务 / 无用户上下文的运维脚本）也会以
        # user=None + session_id 调用 stream_chat，那不是攻击面，不应被拒。
        if user is None and request.published_slug and request.session_id:
            raise PermissionError("公开会话不接受客户端指定的 session_id")

        # Restore agent_profile_id and response_mode from stored session metadata
        # so that page-refreshed sessions correctly resolve the right tools.
        if request.session_id and user is not None:
            stored = await self.storage.describe(request.session_id)
            requested_id = request.agent_profile_id
            self.restore_session_identity(request, stored)
            if (
                stored
                and requested_id is not None
                and request.agent_profile_id != requested_id
            ):
                _logger.info(
                    "session profile locked: session=%s requested=%s forced=%s",
                    request.session_id, requested_id, request.agent_profile_id,
                )

        # 公开发布的智能体（独立聊天页 / 嵌入 widget，无需登录）
        published_profile = None
        if request.published_slug:
            from app.services.agent_profile_service import AgentProfileService

            published_profile = await asyncio.to_thread(
                AgentProfileService().resolve_runtime_published, request.published_slug
            )
            request.agent_profile_id = published_profile.profile_id
            request.response_mode = published_profile.response_mode

        # 公开发布的 profile（widget 嵌入场景）已在上面由 resolve_runtime_published
        # 解析完成；调用方可能根本没有登录用户（user=None），不能走常规的
        # 用户级 profile 解析（_resolve_runtime_profile）。
        if published_profile is not None:
            runtime_profile = published_profile
        else:
            runtime_profile = await self._resolve_runtime_profile(request, user)
        response_mode = runtime_profile.response_mode
        # 模式必须在父上下文里种好：工具 task 里 set() 的 ContextVar 不回写父
        # 上下文，文件工具只能靠这个值判断「解析到网站项目还是会话工作区」。
        set_current_response_mode(response_mode)
        ppt_mode = response_mode == "ppt"
        email_mode = response_mode == "email"

        # 提前设置 user context，确保 register_external_tools 能获取 user_id
        if user is not None:
            set_current_user_id(user.id)
            set_ext_user_id(user.id)
            # 每日配额检查：必须在任何 LLM 调用之前 —— 超限请求零上游成本。
            # PermissionError 由端点层统一转 403。
            if user is not None:
                from app.services.quota_service import check_daily_quota

                # 每日配额读 DB（同步 IO）——放到线程里跑，别堵首 token 前的事件循环。
                await asyncio.to_thread(check_daily_quota, user.id, role=user.role)

        # 组装 Agent 会读磁盘（skills / profile）、构造网关，属同步 IO —— 同样挪到线程。
        # _get_agent 内部无 event-loop 依赖（_build_tool_registry 的 to_thread 只包 handler，
        # 构建本身同步），放到线程里安全。
        # to_thread 不传播 ContextVar，显式传 user_id，确保集成工具按当前用户注册
        _agent_uid = user.id if user is not None else None
        agent = await asyncio.to_thread(self._get_agent, runtime_profile, _agent_uid)

        # LLMOps 运行追踪：本 run 的步骤瀑布收集器（纯内存，事件循环里追加，
        # run 结束的 finally 里落库 —— 失败/断开也能拿到完整 trace）。
        from app.services.trace_recorder import TraceRecorder

        trace = TraceRecorder(
            session_id=request.session_id or "(new)",
            user_id=user.id if user is not None else None,
            agent_profile_id=runtime_profile.profile_id,
            mode=response_mode,
        )

        _logger.info(
            "stream_chat start: session=%s mode=%s profile=%s msg_len=%d files=%d",
            request.session_id or "(new)",
            response_mode,
            runtime_profile.slug,
            len(request.message),
            len(request.files or ()),
        )
        # ensure_session_access 已在 endpoint 层调用，此处不再重复
        await self._load_session_if_needed(agent, request)

        # 记录用户输入到补全缓存
        if user is not None and request.message:
            try:
                from app.services.cache_service import get_cache_service
                await get_cache_service().add_user_input(user.id, request.message)
            except Exception as e:
                _logger.debug("Cache input recording failed: %s", e)

        # Inject design system catalog for PPT mode
        message = request.message
        if ppt_mode:
            # visual_style 与 theme 正交：theme 管色值，style 管形状/留白/纹理。
            # 用户选了风格就注入该风格的完整规则，没选就注入风格目录让模型挑。
            message = self._inject_design_catalog(message, visual_style=request.visual_style)
            edit_hint = await self._get_edit_hint(request.session_id)
            if edit_hint:
                message = message + edit_hint
            # Phase-specific injection — deferred to after session creation (see below)

        website_mode = response_mode == "website"
        if website_mode:
            message = await self._inject_website_catalog(message)

        sheet_mode = response_mode == "office"
        document_mode = response_mode == "office"

        system_prompt = runtime_profile.system_prompt

        session = agent.create_or_get_session(
            session_id=request.session_id,
            system_prompt=system_prompt,
            max_steps=request.max_steps,
            parallel_tool_calls=request.parallel_tool_calls,
        )
        self._normalize_session_limits(
            session,
            response_mode=response_mode,
            requested_max_steps=request.max_steps,
            profile_max_steps=runtime_profile.max_steps,
        )
        metadata = getattr(session, "metadata", {}) or {}
        metadata.update(
            {
                "user_id": user.id if user is not None else None,
                "user_email": user.email if user is not None else None,
                "user_name": user.name if user is not None else None,
                "response_mode": response_mode,
                "agent_profile_id": runtime_profile.profile_id,
                "agent_profile_name": runtime_profile.name,
                "agent_profile_slug": runtime_profile.slug,
                # 会话展示标题：取用户本轮输入（website/email 模式会在其后追加
                # 系统注入的工作流消息，用"首条 user 消息"推导标题会取到内部提示）
                "title": (request.message or "").strip()[:40] or None,
            }
        )
        session.metadata = metadata
        # 单事务完成 owner/profile 绑定与元数据持久化
        # （原先为 assign_owner → assign_agent_profile → save_meta 三段独立事务）
        await self.storage.save_session_meta(
            session,
            user_id=user.id if user is not None else None,
            agent_profile_id=runtime_profile.profile_id,
        )
        approval_queue = self.approval_manager.subscribe(session.session_id)
        # 统一交互协调器：user_input / api_approval / decision 三类「等人」事件
        # 共用一条队列（tagged event，按 kind 映射回各自 SSE 事件名）
        interaction_queue = get_interaction_broker().subscribe(session.session_id)
        set_email_session_id(session.session_id)
        set_data_session_id(session.session_id)
        if response_mode == "website":
            restore_website_dir_for_session(session.session_id)
        else:
            # 非网站模式必须清掉可能残留的网站项目绑定：同一会话从网站
            # 切到通用助手后，ContextVar / 会话缓存里的旧目录会让文件工具
            # 的根目录在轮次间漂移（用户看到「工作区到底在哪」）。
            from app.core.data_path import set_current_website_dir

            set_current_website_dir("")
        # 进程内缓存会随后端重启清空、也不会跨 worker —— website 模式下
        # 按 user/session 前缀从磁盘探测一次最新项目目录，把绑定种回父上下文。
        # 否则文件工具会解析到会话工作区，读项目里的文件全部「文件不存在」。
        if response_mode == "website" and not get_current_website_dir():
            try:
                from app.tools.website_tools import _resolve_current_project

                _project = _resolve_current_project()
                if _project is not None:
                    from app.core.data_path import set_current_website_dir

                    set_current_website_dir(str(_project))
            except Exception:  # noqa: BLE001 —— 探测失败不阻断对话，工具层还会兜底
                _logger.warning("website project probe failed", exc_info=True)
        # A2UI 采集器：每轮 run 从空开始，避免上一轮的界面消息串到这一轮
        try:
            from app.services.a2ui import reset_pending

            reset_pending()
        except Exception:  # noqa: BLE001
            _logger.warning("a2ui reset failed", exc_info=True)
        # 图表采集器：同样必须在**父上下文**里先建好。
        # contextvar 的值会随 create_task 复制进子 task，但子 task 里的 set()
        # 不会回写父上下文 —— 父上下文不预先种一个空 list，子 task 的 append
        # 就写进它自己的副本，_drain_chart_events 永远读到空（图表工具跑完
        # 但前端不显示图的根因）。
        try:
            from app.services.chart_events import reset_session as reset_chart_session

            reset_chart_session(session.session_id)
        except Exception:  # noqa: BLE001
            _logger.warning("chart reset failed", exc_info=True)
        # 产物采集器：同上。Redis 在线时累积跨请求存活，不清就会把上一轮
        # 的 artifactId 挂到本轮新消息上（刷新后点开看到的是旧产物）。
        try:
            from app.services.artifact_events import reset_session as reset_artifact_session

            reset_artifact_session(session.session_id)
        except Exception:  # noqa: BLE001
            _logger.warning("artifact reset failed", exc_info=True)
        if user is not None:
            set_current_user_id(user.id)
            set_ext_user_id(user.id)
        # contextvar 兼容层：定义保留在 app.services.agent_service（外部模块按原路径读取）
        from app.services.agent_service import _current_session_id
        _current_session_id.set(session.session_id)
        ext_session_id_ctx.set(session.session_id)

        yield {
            "event": "session",
            "data": self._session_payload(session),
        }
        yield {
            "event": "run_status",
            "data": {
                "session_id": session.session_id,
                "phase": "thinking",
                "label": "大模型正在思考",
            },
        }

        runtime_queue: asyncio.Queue[AgentEvent | None] = asyncio.Queue()
        state = _RunState()

        # 注入用户记忆上下文（按 mode 装配；ppt 也注入 —— ppt loadout 此前因 not ppt_mode 永不执行）
        if user is not None and not website_mode and not email_mode:
            try:
                # 带 10s 上限：冷启动的模型加载/索引构建绝不能卡住 run
                # （曾经导致整轮对话静默无输出、前端 60s 空闲超时断开）。
                from app.services.memory_loadout import assemble_memory_context_bounded

                memory_context = await assemble_memory_context_bounded(
                    user.id, request.message, response_mode, timeout=10.0,
                )
                if memory_context:
                    _logger.info(f"Injecting memory loadout for user {user.id} mode={response_mode}")
                    message = memory_context + "\n\n---\n\n" + message
                else:
                    _logger.info(f"No memory context found for user {user.id}")
            except Exception as e:
                _logger.warning(f"Memory loadout assembly failed: {e}")

        task_start_time = time.time()

        async def produce_events() -> None:
            nonlocal message
            # 事件流里出现过 error 事件 → 本次任务算失败（用于完成通知）。
            run_had_error = False
            try:
                # message 变量已经包含记忆注入或设计目录注入
                # 如果有文件附件，追加文件描述
                # message 已包含记忆注入或设计目录注入。文件附件在此统一处理：
                # 文本文件追加路径描述；图片直接进多模态 content_parts
                #（支持视觉的模型能真的看到图，而不是只能看路径字符串）。
                user_message = await self._build_user_input(message, request)
                # 上传文件清单挂到 session：engine._append_user_message 会把它写进
                # 用户消息 metadata，前端刷新后据此恢复附件展示（注入段已剥离）。
                if request.files:
                    try:
                        session._pending_user_metadata = {
                            "uploaded_files": [
                                {
                                    "name": f.filename,
                                    "rel_path": getattr(f, "rel_path", None) or f.file_path,
                                }
                                for f in request.files
                            ]
                        }
                    except Exception:  # noqa: BLE001
                        pass
                _ctx_msgs = getattr(getattr(session, "context", None), "_messages", [])
                _logger.info(f"produce_events: starting, user_msg_len={len(user_message)}, context_msgs={len(_ctx_msgs)}")
                # M6-A8：LLM mock 模式（压测专用，LLM_MOCK_ENABLED，默认关闭）。
                # 发一个 delta 后立刻 done，不调用真实 LLM —— 走完 SSE 全链路
                # （建会话/鉴权/持久化/前端协议）但零上游成本、零模型延迟。
                # 事件序列与真实模式一致，前端协议不变。
                if getattr(self.settings, "llm_mock_enabled", False):
                    _logger.info("produce_events: LLM mock mode, skipping real LLM call")
                    mock_text = _LLM_MOCK_RESPONSE
                    await runtime_queue.put(
                        AgentEvent(
                            type="text_delta",
                            data={"content": mock_text},
                            session_id=session.session_id,
                            step=0,
                        )
                    )
                    await runtime_queue.put(
                        AgentEvent(
                            type="done",
                            session_id=session.session_id,
                            step=1,
                            data={
                                "reason": "stop",
                                "usage": {
                                    "input_tokens": _LLM_MOCK_INPUT_TOKENS,
                                    "output_tokens": _LLM_MOCK_OUTPUT_TOKENS,
                                    "total_tokens": _LLM_MOCK_INPUT_TOKENS + _LLM_MOCK_OUTPUT_TOKENS,
                                },
                                "latency_ms": _LLM_MOCK_LATENCY_MS,
                                "llm_calls": 1,
                                "model": self.settings.openai_model,
                            },
                        )
                    )
                    return

                event_count = 0
                # M6-A5：整个 run 包一个 LLM 并发槽位（一个 run = 一次 LLM 会话时段）。
                # 闸门故障会自行降级为本地信号量 / 直接放行，不会中断 SSE。
                # 注意只包住 LLM 流，DB 持久化在下面的 finally 里，不占闸门槽位。
                async with get_llm_gate().slot():
                    # R-9：必须显式关闭事件流生成器。``async for`` 中途退出
                    # 不会触发上游生成器的 ``aclose()``，而上游是在
                    # ``async with self.session.lock`` 内部 yield 的 ——
                    # 不关闭就会把会话锁永久占住，该会话后续所有 run 全部阻塞。
                    async with contextlib.aclosing(
                        agent.stream_events(user_message, session=session)
                    ) as event_stream:
                        async for event in event_stream:
                            event_count += 1
                            if getattr(event, "type", None) == "error":
                                run_had_error = True
                            trace.on_event(event)
                            await runtime_queue.put(event)
                _ctx_msgs = getattr(getattr(session, "context", None), "_messages", [])
                _logger.info(f"produce_events: done, events={event_count}, context_msgs={len(_ctx_msgs)}")
            except Exception as e:
                _logger.error(f"produce_events: exception: {e}", exc_info=True)
                # 异常只 log + re-raise 会让 SSE 静默结束（无 error、无 done）：
                # finally 照样 put(None)，pump 见哨兵就 break，前端 runStatus
                # 卡在 thinking、产物侧栏不刷新。
                # 补发一个 error 事件让前端能正确收尾。
                try:
                    await runtime_queue.put(AgentEvent(
                        type="error",
                        session_id=getattr(session, "session_id", "") or "",
                        step=0,
                        data={"message": str(e), "error_type": type(e).__name__},
                    ))
                except Exception:  # noqa: BLE001 —— 补发失败不能掩盖原异常
                    pass
                raise
            finally:
                task_had_error = run_had_error
                try:
                    if hasattr(session, "system_prompt"):
                        # 两步落库必须**各自独立**失败处理。
                        #
                        # 曾经它们在同一个 try 里顺序执行：save_meta 抛错
                        # （实测 MySQL `metadata_json` 撞 TEXT 64KB 上限，
                        # 报 1406 Data too long）会让后面的消息落库整轮不执行。
                        # 后果是用户看到「模型说了话但界面没内容」，刷新后
                        # 只剩思考（挂在更早的消息上），工具链也断在中间 ——
                        # 表现和「模型没回复」几乎一样，极难定位。
                        #
                        # 消息是用户可见的产出，元数据只是内部状态。让后者
                        # 拖垮前者是本末倒置，所以拆成两个独立 try。
                        _logger.info(f"produce_events finally: saving meta for session {session.session_id}")
                        try:
                            await asyncio.shield(self.storage.save_meta(session))
                        except asyncio.CancelledError:
                            raise
                        except Exception as meta_exc:  # noqa: BLE001
                            # 元数据失败只降级不致命：会话下一轮会重建 metadata，
                            # 而已经生成的回复必须留住。
                            _logger.warning(
                                "save_meta failed (session=%s)，继续落库消息：%s",
                                session.session_id,
                                meta_exc,
                                exc_info=True,
                            )

                        # 保存消息到数据库（wuwei 的 AgentSession 只在内存中存储消息）
                        _logger.info(f"produce_events finally: persisting messages for session {session.session_id}")
                        await asyncio.shield(self._persist_session_messages(session))
                        _logger.info(f"produce_events finally: done for session {session.session_id}")

                except asyncio.CancelledError:
                    _logger.warning(f"produce_events finally: cancelled for session {session.session_id}")
                    task_had_error = True
                except Exception as e:
                    _logger.warning(f"produce_events finally: error for session {session.session_id}: {e}", exc_info=True)
                    task_had_error = True
                finally:
                    # LLMOps：run 结束（含失败/取消）落一行 trace。
                    # 放在 producer 的 finally —— 客户端断开取消 producer 时也能拿到。
                    if run_had_error and trace.status == "running":
                        trace.status = "error"
                        trace.error = trace.error or "run failed"
                    try:
                        await asyncio.shield(trace.flush())
                    except asyncio.CancelledError:
                        pass

                    # usage 兜底：正常路径在 done/error 事件里记账；客户端断开
                    # （producer 被取消）走不到那里，该轮 token 会全漏统计。
                    # 用会话内存里的 last_usage / 已收文本估算补记。
                    if not state.usage_recorded and user is not None and session is not None:
                        try:
                            await asyncio.shield(self._record_usage_event(
                                session=session,
                                request=request,
                                user=user,
                                event_data={"interrupted": True},
                                tool_names=state.tool_names,
                                response_mode=response_mode,
                                agent_profile_id=runtime_profile.profile_id,
                                collected_text=state.collected_text,
                                agent=agent,
                            ))
                            _logger.info(
                                "recorded interrupted usage: session=%s chars=%d",
                                session.session_id, len(state.collected_text),
                            )
                        except asyncio.CancelledError:
                            pass
                        except Exception as usage_err:
                            _logger.warning(f"interrupted usage record failed: {usage_err}")

                    # 任务完成/失败通知（异步，不阻塞 SSE）
                    if user is not None:
                        task_duration = time.time() - task_start_time
                        try:
                            from app.services.notification_service import send_task_complete_notification
                            from app.core.config import get_settings
                            settings = get_settings()
                            frontend_base = settings.get_cors_allow_origins()[0] if settings.get_cors_allow_origins() else ""
                            asyncio.create_task(
                                send_task_complete_notification(
                                    user_id=user.id,
                                    session_id=session.session_id,
                                    task_summary=state.collected_text[:300] if state.collected_text else "",
                                    duration_seconds=task_duration,
                                    frontend_base_url=frontend_base,
                                    is_error=task_had_error,
                                )
                            )
                        except Exception as notify_err:
                            _logger.warning(f"Failed to schedule task notification: {notify_err}")

                    await runtime_queue.put(None)

        producer = asyncio.create_task(produce_events())
        runtime_task = asyncio.create_task(runtime_queue.get())
        approval_task = asyncio.create_task(approval_queue.get())
        interaction_task = asyncio.create_task(interaction_queue.get())

        # Keepalive: 每 15 秒发送一次注释防止连接超时
        KEEPALIVE_INTERVAL = 15
        loop = asyncio.get_running_loop()
        last_event_time = loop.time()

        try:
            while True:
                # 使用 timeout 避免无限等待，以便发送 keepalive
                done, _ = await asyncio.wait(
                    {runtime_task, approval_task, interaction_task},
                    timeout=KEEPALIVE_INTERVAL,
                    return_when=asyncio.FIRST_COMPLETED,
                )

                # 如果没有事件且距上次事件超过 keepalive 间隔，发送 keepalive
                current_time = loop.time()
                if not done and (current_time - last_event_time) >= KEEPALIVE_INTERVAL:
                    yield {"event": "keepalive", "data": {"timestamp": int(current_time)}}
                    last_event_time = current_time
                    continue

                if done:
                    last_event_time = current_time

                runtime_ended = False
                if runtime_task in done:
                    event = runtime_task.result()
                    if event is None:
                        # 不立即 break：先消费同批完成的 approval/user_input，
                        # 避免 done 竞态丢失最后一个审批事件
                        runtime_ended = True
                    else:

                        if event.type == "text_delta":
                            first_text_delta = not state.saw_text_delta
                            state.saw_text_delta = True
                            state.append_text(event.data.get("content", ""))
                            if ppt_mode:
                                if first_text_delta:
                                    yield {
                                        "event": "run_status",
                                        "data": {
                                            "session_id": session.session_id,
                                            "phase": "generating_ppt",
                                            "label": "正在生成 PPT 内容与版式",
                                        },
                                    }
                                # PPT 模式不转发 text_delta（LLM 思考文本）到聊天气泡；
                                # 文本仍累计到 state.collected_text 用于用量记账。
                                # 只跳过这一条事件的 SSE 映射，不影响后续
                                # tool_start / tool_results / reasoning 等事件。
                                runtime_task = asyncio.create_task(runtime_queue.get())
                                continue
                            if not ppt_mode and first_text_delta:
                                yield {
                                    "event": "run_status",
                                    "data": {
                                        "session_id": session.session_id,
                                        "phase": "streaming",
                                        "label": "大模型正在输出",
                                    },
                                }

                        if event.type == "tool_start":
                            tool_name = event.data.get("tool_name")
                            if isinstance(tool_name, str) and tool_name:
                                state.tool_names.append(tool_name)

                        if ppt_mode and event.type == "done":
                            async for chunk in self._handle_ppt_done(
                                state,
                                session=session,
                                request=request,
                                user=user,
                                agent=agent,
                                runtime_profile=runtime_profile,
                                event=event,
                            ):
                                yield chunk
                            runtime_task = asyncio.create_task(runtime_queue.get())
                            continue

                        # 统一 done 处理：先按模式分流（website artifact / 截断提示），
                        # 再记录 usage 并映射 done 事件。原先通用分支先 continue，
                        # 导致 website_mode 分支与 finish_reason=length 截断提示成为死代码。
                        if event.type == "done":
                            async for chunk in self._handle_done_event(
                                state,
                                session=session,
                                request=request,
                                user=user,
                                agent=agent,
                                runtime_profile=runtime_profile,
                                response_mode=response_mode,
                                website_mode=website_mode,
                                document_mode=document_mode,
                                sheet_mode=sheet_mode,
                                event=event,
                            ):
                                yield chunk
                            runtime_task = asyncio.create_task(runtime_queue.get())
                            continue

                        if event.type == "error" and not state.usage_recorded:
                            await self._note_error_usage(
                                state,
                                session=session,
                                request=request,
                                user=user,
                                agent=agent,
                                runtime_profile=runtime_profile,
                                response_mode=response_mode,
                                event=event,
                            )

                        mapped = self._map_agent_event(event, session)
                        if mapped is not None:
                            yield mapped
                        runtime_task = asyncio.create_task(runtime_queue.get())

                if approval_task in done:
                    approval = approval_task.result()
                    func_name = approval.get("tool_name", "")
                    display_name_map = self._get_display_name_map()
                    approval["tool_name"] = display_name_map.get(func_name, func_name)
                    yield {
                        "event": "approval_required",
                        "data": approval,
                    }
                    approval_task = asyncio.create_task(approval_queue.get())

                if interaction_task in done:
                    # 统一交互协调器的 tagged event：按 kind 映射回各自 SSE 事件名
                    # （payload 原样透传，附带 interaction_id / kind）
                    tag = interaction_task.result()
                    sse_event = KIND_EVENTS.get(tag.get("kind", ""))
                    if sse_event is not None:
                        yield {
                            "event": sse_event,
                            "data": tag,
                        }
                    interaction_task = asyncio.create_task(interaction_queue.get())

                # 同批已消费 approval/interaction 后再结束流
                if runtime_ended:
                    break
            # 对话结束后触发分层蒸馏 pipeline（L0→L1→L2→L3）
            _logger.info(f"Memory pipeline conditions: user={user is not None}, collected_text_len={len(state.collected_text) if state.collected_text else 0}, ppt_mode={ppt_mode}, website_mode={website_mode}, message={request.message[:50] if request.message else ''}")
            if user is not None and request.message and not ppt_mode and not website_mode:
                try:
                    from app.services.memory_pipeline import get_pipeline
                    ai_response = state.collected_text[:2000] if state.collected_text else ""
                    # 优先用 done 事件 usage；无则用文本估算，避免写入假数据字段
                    memory_tokens = state.turn_total_tokens
                    if memory_tokens <= 0 and ai_response:
                        memory_tokens = self._estimate_tokens_from_text(ai_response)
                    asyncio.create_task(
                        get_pipeline().on_turn_complete(
                            user_id=user.id,
                            session_id=request.session_id,
                            user_message=request.message,
                            assistant_message=ai_response,
                            mode=response_mode,
                            tokens_used=max(0, int(memory_tokens)),
                        )
                    )
                    _logger.info(f"Memory pipeline triggered for user {user.id} tokens_used={memory_tokens}")
                except Exception as e:
                    _logger.warning(f"Memory pipeline trigger failed: {e}")

        finally:
            _logger.info(
                "stream_chat end: session=%s mode=%s tools=%s text_len=%d",
                session.session_id,
                response_mode,
                state.tool_names,
                len(state.collected_text),
            )
            self.approval_manager.unsubscribe(session.session_id, approval_queue)
            # 统一交互协调器退订（同时 cancel 该会话全部挂起交互：表单 / API
            # 审批 / 决策 —— 等价于原 cleanup_session_decisions 的孤儿清理）
            ApprovalBlocker.unsubscribe(session.session_id)
            for task in (runtime_task, approval_task, interaction_task):
                if not task.done():
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task
            if not producer.done():
                producer.cancel()
                # Shield to keep the producer's DB cleanup (save_meta) from
                # being cancelled alongside the SSE stream — prevents leaked
                # connections when the client disconnects mid-stream.
                with contextlib.suppress(asyncio.CancelledError):
                    await asyncio.shield(producer)
            else:
                with contextlib.suppress(Exception):
                    producer.result()
