"""AgentService 门面：组合 factory / orchestrator / artifacts / prompts。

拆分自原单文件 ``app/services/agent_service.py``（TECH-DEBT-2026-09）：
- factory.AgentFactory      —— Agent/中间件栈/工具注册表构建 + 并发补丁
- orchestrator.StreamOrchestrator —— stream_chat SSE 编排主循环
- artifacts.ArtifactFactory —— PPT/website 工件与 PPTX 导出
- prompts                   —— PPT/website 目录注入文案（资源文件）

组合方式为 Mixin 继承：AgentService(Factory, Orchestrator, ArtifactFactory)，
各模块方法整段搬移、通过 self 访问宿主状态，保证公共 API 与行为零变更。
"""

from typing import Any

import asyncio

from cachetools import TTLCache

from app.core.config import Settings, get_settings
from app.db.models import ApprovalModel, PptArtifactModel, UserModel
from sqlalchemy import select

from app.db.session import create_db_session
from app.schemas.agent import AgentStreamRequest
from app.services.agent import prompts
from app.services.agent.artifacts import ArtifactFactory
from app.services.agent.factory import AgentFactory
from app.services.agent.orchestrator import StreamOrchestrator
from app.services.agent_profile_service import AgentProfileService, RuntimeAgentProfile
from app.services.approval_manager import ApprovalManager
from app.services.external_system_service import UserInputBlocker
from app.services.ppt_artifact_service import PptArtifactService
from app.services.session_storage import DatabaseAgentStorage
from app.services.tool_config_service import ToolConfigService


class _AgentCache(TTLCache):
    """带淘汰回调的 TTLCache。

    当前 cachetools 版本的 `TTLCache.__init__` 没有 `on_evict` 参数，
    且两种淘汰走**不同**的路径：
    - **容量超限** → `Cache.__setitem__` → `popitem()`
    - **TTL 过期** → `TTLCache.expire()`（它自己遍历链表删除，
      完全不经过 `popitem`）

    所以必须**同时覆写** `popitem()` 与 `expire()`，否则 TTL 过期那条
    路会漏掉回调 —— 而凭据轮换恰恰走的是 TTL 路径（缓存键变了导致旧项
    成为孤儿，最终靠 expire 清掉）。

    用途：淘汰 agent 时关闭它的 LLM 网关连接池（否则每 5 分钟的
    凭据轮换都会泄漏一个 httpx 连接池）。
    """

    def __init__(self, *args, on_evict=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._on_evict = on_evict

    def popitem(self):
        key, value = super().popitem()
        if self._on_evict is not None:
            try:
                self._on_evict(key, value)
            except Exception:  # noqa: BLE001 —— 清理失败不该影响缓存语义
                import logging

                logging.getLogger("agent").debug("agent 淘汰回调失败", exc_info=True)
        return key, value

    def expire(self, time=None):
        """TTL 过期路径：先取出过期项，再逐个回调。

        `TTLCache.expire()` 只返回 `(key, value)` 列表，不触发任何钩子。
        这里在返回前对每一项调 `_on_evict`。
        """
        expired = super().expire(time)
        if self._on_evict is not None and expired:
            import logging

            for key, value in expired:
                try:
                    self._on_evict(key, value)
                except Exception:  # noqa: BLE001
                    logging.getLogger("agent").debug(
                        "agent TTL 淘汰回调失败", exc_info=True
                    )
        return expired


class AgentService(AgentFactory, StreamOrchestrator, ArtifactFactory):
    """智能体服务门面：保持原 agent_service.py 的全部公共 API。"""

    # PPT/website 目录注入（staticmethod，实现在 prompts 模块，文案在资源文件中）
    _inject_design_catalog = staticmethod(prompts.inject_design_catalog)
    _scan_website_catalog = staticmethod(prompts.scan_website_catalog)
    _inject_website_catalog = staticmethod(prompts.inject_website_catalog)

    def __init__(
        self,
        settings: Settings,
        storage: DatabaseAgentStorage | None = None,
        approval_manager: ApprovalManager | None = None,
    ) -> None:
        self.settings = settings
        self.storage = storage or DatabaseAgentStorage()
        self.approval_manager = approval_manager or ApprovalManager(
            timeout_seconds=settings.hitl_timeout_seconds
        )
        self.ppt_artifacts = PptArtifactService()
        self.agent_profiles = AgentProfileService()
        self.tool_configs = ToolConfigService()
        # LRU 缓存：最多 50 个 Agent，1 小时过期
        #
        # 用子类在淘汰时关闭网关连接池（§5.2）：企业 Cookie 提供商的缓存键
        # 里带 `rotation_bucket = time // 300`，每 5 分钟必然 miss 一次 →
        # 重建 agent（含新建 `httpx.AsyncClient` 20 连接池 + SSL 上下文）。
        # 旧 agent 被丢弃时**不会**关闭它的连接池，
        # `NativeLLMGateway.aclose()` 全仓无调用方 —— 等于每 5 分钟泄漏
        # 一个连接池。
        #
        # 为什么用子类而不是 `on_evict=`：当前 cachetools 版本的
        # `TTLCache.__init__` 没有 `on_evict` 参数（那是 5.x 的 `Cache` 才有）。
        # 覆写 `popitem()` 是唯一能同时覆盖「TTL 过期」与「容量淘汰」的钩子
        # —— `__setitem__` 里的两种淘汰都走它。
        self._agents: TTLCache[tuple, Any] = _AgentCache(
            maxsize=50, ttl=3600, on_evict=self._close_evicted_agent
        )
        self._cached_display_name_map: dict[str, str] | None = None

    @staticmethod
    def _close_evicted_agent(key: tuple, agent: Any) -> None:
        """淘汰 agent 时关闭其 LLM 网关连接池。

        网关的 `aclose()` 是 async 的，而 cachetools 的 on_evict 是同步回调
        （可能在任意线程/事件循环里被调用）。这里用一个短超时的
        `asyncio.run` 兜底：拿不到运行中的 loop 就新建一个只跑关闭协程的
        loop；已经有关闭动作在跑（RuntimeError）就跳过 —— 关连接池是
        尽力而为，不该因为时序问题抛到调用方。
        """
        llm = getattr(agent, "llm", None)
        aclose = getattr(llm, "aclose", None)
        if aclose is None:
            return
        try:
            import asyncio
            import inspect

            if not inspect.iscoroutinefunction(aclose):
                # 同步的 close（或其他清理方法）：直接调
                aclose()
                return
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None
            if loop is not None:
                # 已在事件循环里：不能 run，排一个任务即可（尽力而为）
                loop.create_task(aclose())
            else:
                asyncio.run(aclose())
        except Exception:  # noqa: BLE001 —— 清理失败不该影响业务
            import logging

            logging.getLogger("agent").debug(
                "关闭被淘汰 agent 的 LLM 连接池失败", exc_info=True
            )

    def _get_display_name_map(self) -> dict[str, str]:
        if self._cached_display_name_map is None:
            self._cached_display_name_map = self.tool_configs.build_display_name_map()
        return self._cached_display_name_map

    def ensure_ready(self) -> None:
        self._ensure_llm_configured()

    def clear_agent_cache(self) -> None:
        self._agents.clear()

    def _runtime_from_mode(self, response_mode: str, system_prompt: str | None = None) -> RuntimeAgentProfile:
        profile = self.tool_configs.get_runtime_profile(response_mode)
        return RuntimeAgentProfile(
            profile_id=None,
            name=response_mode,
            slug=response_mode,
            response_mode=profile.mode,
            system_prompt=system_prompt or self.settings.agent_system_prompt,
            builtin_tools=profile.builtin_tools,
            approval_tools=profile.approval_tools,
            signature=profile.signature,
            skills=(),
        )

    async def _resolve_runtime_profile(self, request: AgentStreamRequest, user: UserModel | None) -> RuntimeAgentProfile:
        if request.agent_profile_id is not None:
            if user is None:
                raise PermissionError("Agent profile requires an authenticated user")
            return await asyncio.to_thread(
                self.agent_profiles.resolve_runtime,
                request.agent_profile_id,
                user,
                approval_mode=request.approval_mode,
            )
        if user is not None:
            from app.services.approval_policy import normalize_approval_mode

            return await asyncio.to_thread(
                self.agent_profiles.resolve_runtime_by_mode,
                request.response_mode,
                user,
                approval_mode=normalize_approval_mode(request.approval_mode),
            )
        return self._runtime_from_mode(request.response_mode, request.system_prompt)

    async def ensure_profile_access(self, request: AgentStreamRequest, user: UserModel) -> None:
        """对话入口的智能体权限拦截。

        商店里看不到 ≠ 用不了：用户可以手改请求体塞一个 profile_id 进来。
        所以真正动手前必须再查一次授权 —— 不可用的智能体在这里被直接
        403 掉，模型根本不会被唤醒（而不是让它跑一轮再报错）。

        三种越权场景都拦在这：

        - profile_id 指向未授权/未启用/暂不开放的智能体；
        - 不带 profile_id 时按 response_mode 落到内置智能体，而那个内置
          智能体当前不可用（例如"网站工程师"被设为暂不开放）；
        - 会话已绑定某个 profile，但该 profile 后来被收回权限。
        """
        if user is None:
            return

        def _check() -> None:
            from app.db.models import AgentProfileModel

            with create_db_session() as db:
                profile_id = request.agent_profile_id
                if profile_id is None:
                    # 未指定 profile：按模式找内置；找不到/不可用一律拒绝
                    # （不能悄悄退回 general —— 那等于让被禁用的智能体
                    #   以"通用助手"的身份继续跑）。
                    profile = db.scalar(
                        select(AgentProfileModel).where(
                            AgentProfileModel.slug == request.response_mode,
                            AgentProfileModel.is_builtin.is_(True),
                        )
                    )
                    if profile is None:
                        # 没有该模式的内置智能体（例如 video 模式已下线）：
                        # 允许按普通模式跑，不做拦截。
                        return
                else:
                    profile = db.get(AgentProfileModel, profile_id)
                    if profile is None:
                        raise PermissionError("智能体不存在或已被删除。")

                service = self.agent_profiles
                if not service._is_profile_available_to_user(db, profile, user):
                    raise PermissionError(
                        f"你没有使用「{profile.name}」的权限，请联系管理员开通。"
                    )

        await asyncio.to_thread(_check)

    async def ensure_session_access(self, request: AgentStreamRequest, user: UserModel) -> None:
        """会话归属校验：**只能访问自己的会话，管理员也不例外**。

        为什么管理员不放行：对话里常有员工写给 AI 的私事、粘贴的密钥、
        未公开的方案。管理员需要的是"平台是否健康"，不是"某人在聊什么"。
        需要排障时应当走可审计的途径（后台的会话分析只给聚合统计，不给
        正文），而不是让每个管理员默认能翻全部聊天记录。

        想看会话内容必须先有该会话的 user_id 归属；未归属的历史会话仍允许
        访问（兼容老数据），但有消息的未归属会话一律拒绝。
        """
        if not request.session_id:
            return
        owner_id = await self.storage.get_owner_id(request.session_id)
        if owner_id is not None:
            if owner_id != user.id:
                raise PermissionError("当前用户无权访问该会话。")
        else:
            # Session is unowned — allow access but verify it's empty or new.
            # If the session already has messages with a different user context,
            # it's likely a stale unowned session, deny access.
            msg_count = await self.storage.get_message_count(request.session_id)
            if msg_count > 0:
                raise PermissionError("会话未绑定用户且已有消息记录，当前用户无权访问。")

    async def _ensure_record_owner(
        self,
        record_id: str,
        model_type: type[ApprovalModel | PptArtifactModel],
        user: UserModel,
    ) -> None:
        """制品/审批归属校验（决策 1，2026-12-04）：管理员也不例外。

        此前这里用 ``not is_admin_like(user.role)`` 放行管理员，而
        ``ensure_session_access`` 明确拒绝管理员 —— 同一份对话产物（PPT
        deck 就是对话产物）走两条路两个结果，管理员能读到他人会话全文且
        无审计。现在统一为"只能访问自己的"，与会话访问同口径。

        确需代查走 ``conversation:read_any`` 权限点 + 强制审计（由后台
        专门的代查端点承担，不在这个通用方法里开后门）。
        """
        def _run():
            with create_db_session() as db:
                row = db.get(model_type, record_id)
                if row is None:
                    return None
                return row.session_id
        session_id = await asyncio.to_thread(_run)
        if not session_id:
            return
        owner_id = await self.storage.get_owner_id(session_id)
        if owner_id is not None and owner_id != user.id:
            raise PermissionError("当前用户无权访问此资源。")
        # 无主会话的制品一律拒绝（与 ensure_session_access 对"有消息的无主
        # 会话"的判定一致），不再给管理员开例外。
        if owner_id is None:
            raise PermissionError("资源所属会话未绑定用户，当前用户无权访问。")

    async def decide_approval(
        self,
        approval_id: str,
        *,
        status: str,
        reason: str | None = None,
        modified_arguments: dict[str, Any] | None = None,
        response: str | None = None,
        current_user: UserModel | None = None,
    ) -> dict[str, Any]:
        if current_user is not None:
            await self._ensure_record_owner(approval_id, ApprovalModel, current_user)
        return await self.approval_manager.decide(
            approval_id, status=status, reason=reason,
            modified_arguments=modified_arguments, response=response,
        )

    async def get_session_state(self, session_id: str) -> dict[str, Any]:
        stored = await self.storage.describe(session_id)
        if stored is None:
            stored = {"session_id": session_id, "storage": "sqlalchemy", "message_count": 0}
        stored["pending_approvals"] = await self.approval_manager.get_pending(session_id)
        return stored

    async def get_ppt_artifact(self, artifact_id: str, current_user: UserModel | None = None) -> dict[str, Any] | None:
        if current_user is not None:
            await self._ensure_record_owner(artifact_id, PptArtifactModel, current_user)
        return await self.ppt_artifacts.get(artifact_id)

    async def export_pptx(
        self,
        artifact_id: str,
        *,
        canvas_format: str | None = None,
        theme: str | None = None,
        use_native_shapes: bool = True,
        use_compat_mode: bool = False,
        transition: str | None = None,
        animation: str | None = None,
        enable_notes: bool = True,
        current_user: UserModel | None = None,
    ) -> bytes:
        """Export a PPT artifact as a native .pptx file.

        Converts the SVG pages stored in the artifact into DrawingML shapes
        and assembles a complete PowerPoint file.
        """
        if current_user is not None:
            await self._ensure_record_owner(artifact_id, PptArtifactModel, current_user)

        artifact = await self.ppt_artifacts.get(artifact_id)
        if artifact is None:
            raise FileNotFoundError(f"PPT 产物 {artifact_id} 不存在")

        svgs = self.ppt_artifacts.extract_svgs_from_artifact(artifact)
        if not svgs:
            raise ValueError("产物中没有可导出的幻灯片")

        # 在线程池中执行同步的 PPTX 生成，防止阻塞事件循环
        import asyncio
        return await asyncio.to_thread(
            self._export_pptx_sync,
            artifact_id,
            svgs,
            canvas_format,
            use_native_shapes,
            use_compat_mode,
            transition,
            animation,
            enable_notes,
        )

    async def list_user_sessions(self, user_id: int) -> list[dict[str, Any]]:
        return await self.storage.list_user_sessions(user_id)

    async def delete_session(self, session_id: str, current_user: UserModel) -> None:
        # 与 ensure_session_access 同一套口径：管理员不能删除别人的会话
        # （删除是不可逆的，比读取更需要收紧）。
        owner_id = await self.storage.get_owner_id(session_id)
        if owner_id is not None and owner_id != current_user.id:
            raise PermissionError("当前用户无权删除该会话。")
        await self.storage.delete(session_id)

    async def submit_user_input(self, session_id: str, params: dict[str, object], current_user: UserModel) -> dict[str, object]:
        """接收用户为集成接口提交的参数，以系统消息注入上下文并触发重试。

        前端提交的 params 格式：
        {
            "api_name": "search_issues",
            "values": {"assignee": "张三", "jql": "status=open"},
        }
        """
        session = await self.storage.load(session_id)
        if session is None:
            raise ValueError("会话不存在")
        owner_id = await self.storage.get_owner_id(session_id)
        if owner_id is not None and owner_id != current_user.id:
            raise PermissionError("当前用户无权操作该会话")

        api_name = params.get("api_name", "")
        values = params.get("values", {})
        if not isinstance(values, dict):
            values = {}

        # 解析 Future，让阻塞的 handler 继续执行
        await UserInputBlocker.resolve(session_id, values)

        return {"status": "ok", "session_id": session_id, "api_name": api_name, "values": values}


from app.core.singleton import ThreadSafeSingleton  # noqa: E402

_agent_service_singleton = ThreadSafeSingleton(lambda: AgentService(get_settings()))


def get_agent_service() -> AgentService:
    return _agent_service_singleton.get()


def clear_agent_service_cache() -> None:
    _agent_service_singleton.reset()
