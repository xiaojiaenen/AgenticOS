import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError, OperationalError

# 在读取 Settings 之前，将 .env 加载到 os.environ
# 让只认 os.environ 的第三方库也能拿到配置
#
# override=False：已存在的环境变量优先于 .env。
#  - 容器/CI 注入的环境变量必须能覆盖 .env 中的开发默认值；
#  - 测试通过 os.environ 注入临时 DATABASE_URL，不能被 .env 覆盖回去。
_env_file = Path(__file__).resolve().parent.parent / ".env"
if _env_file.exists():
    load_dotenv(_env_file, override=False)

from app.api.router import api_router
from app.core.config import get_settings
from app.core.redis import init_redis, close_redis
from app.db.session import init_db
from app.services.llm_gate import get_llm_gate

logger = logging.getLogger(__name__)

settings = get_settings()
# Ensure process env matches Settings so libraries that only read os.environ
# use the same backend/.env values.
if settings.openai_api_key:
    os.environ["OPENAI_API_KEY"] = settings.openai_api_key
if settings.openai_base_url:
    os.environ["OPENAI_BASE_URL"] = settings.openai_base_url
if settings.openai_model:
    os.environ["OPENAI_MODEL"] = settings.openai_model
if settings.redis_url:
    os.environ.setdefault("REDIS_URL", settings.redis_url)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    # 结构化日志上下文（横切 2.4）：root logger 挂 filter，
    # 所有 logger 的输出自动携带 request_id/user_id/session_id 字段。
    # uvicorn 有自己的 handler，但 root filter 对它的 propagate 日志同样生效。
    from app.core.log_context import RequestContextFilter

    _ctx_filter = RequestContextFilter()
    for _handler in logging.getLogger().handlers:
        _handler.addFilter(_ctx_filter)

    try:
        init_db()
    except Exception:
        logger.critical("Database initialization failed. Check DATABASE_URL and disk space.", exc_info=True)
        raise

    # 网站部署自愈：上次进程在"批准之后、发布之前"被杀会留下
    # status=approved/publishing 的半状态。启动时重新执行或标 failed，
    # 否则这些记录卡在没有重试入口的中间态。
    try:
        from app.services.website_deploy_service import WebsiteDeployService

        recovered = await asyncio.to_thread(WebsiteDeployService.self_heal_stuck_deploys)
        if recovered:
            logger.warning("startup: recovered %d stuck website deploys", recovered)
    except Exception:  # noqa: BLE001 —— 自愈失败不阻断启动
        logger.warning("website deploy self-heal skipped at startup", exc_info=True)

    # 初始化 Redis（留空则使用内存 fallback）
    await init_redis(settings.redis_url, settings.redis_cluster)

    # 重启收尸：上次进程中断时还在 running 的后台任务已死，标记为 error，
    # 否则评测/追踪页面永远显示「执行中」却没有终态。
    try:
        from app.services.startup_cleanup import mark_interrupted_runs

        try:
            counts = await asyncio.to_thread(mark_interrupted_runs)
        except RuntimeError:
            # 容器线程/进程上限打满时 `to_thread` 抛
            # `RuntimeError: can't start new thread`（pthread_create EAGAIN）。
            # 收尸是启动期的一次性维护动作，同步跑一遍就够，不该因此起不来。
            logger.warning("线程池不可用，启动收尸改为同步执行")
            counts = mark_interrupted_runs()
        if counts.get("eval_runs") or counts.get("traces"):
            logger.warning("startup cleanup: %s", counts)
    except Exception:
        logger.warning("startup cleanup failed", exc_info=True)

    # LLM 全局并发闸：本地信号量必须在事件循环内创建（asyncio.Semaphore
    # 绑定 loop），因此在这里而不是模块导入时配置。关闭时 slot() 是 no-op。
    llm_gate = get_llm_gate()
    llm_gate.configure(settings)
    if settings.llm_gate_enabled:
        logger.info(
            "LLM concurrency gate enabled: max=%d lease=%ss wait=%ss",
            settings.llm_gate_max_concurrency,
            settings.llm_gate_lease_seconds,
            settings.llm_gate_wait_seconds,
        )

    # 从数据库加载历史输入到缓存
    from app.services.cache_service import get_cache_service
    await get_cache_service().load_history_from_db()

    # 记忆检索预热（后台，不阻塞启动）：
    # 本地 embedding 模型首次加载 + 索引构建在冷启动时可能是数十秒甚至
    # 数分钟级。若发生在用户第一个请求里，SSE 在产出任何事件前就静默长时间
    # 无数据，前端 60s 空闲超时会中断请求 —— 用户看到「没有任何输出就停止」。
    async def _warm_memory_retriever() -> None:
        try:
            from app.services.memory_retriever import get_retriever

            await get_retriever().retrieve(0, "warmup", layers=("L1",), char_budget=128, limit=1)
            logger.info("memory retriever warmed up")
        except Exception:  # noqa: BLE001 —— 预热失败不影响启动
            logger.debug("memory retriever warmup failed", exc_info=True)

    if (settings.environment or "").strip().lower() != "test":
        try:
            asyncio.create_task(_warm_memory_retriever())
        except RuntimeError:
            pass

    # M6-C：幂等写入 Casbin 内置策略与内置角色（失败不阻断启动）
    try:
        from app.services.permission_service import ensure_default_policies, start_policy_listener

        ensure_default_policies()
        # Casbin 策略失效广播 listener（多实例毫秒级 reload，3H 档 A）
        await start_policy_listener()
        # OpenTelemetry（战线 D，OTEL_ENABLED 默认关闭；no-op 安全）
        from app.services.otel_service import init_otel

        init_otel()
    except Exception:
        logger.exception("Failed to seed default permission policies")

    # 外部厂商预设插件（PROVIDER_PRESETS_DIR）。
    #
    # 公开仓库只内置通用厂商，企业内网网关（SSO、自签证书、私有注册表）
    # 通过该目录注入。必须在 worker 进程也执行一次 —— 导出任务在 worker 里
    # 跑，那里没有 backend 的 lifespan。
    try:
        from app.services.llm_providers.presets import load_external_presets

        loaded = load_external_presets()
        if loaded:
            logger.info("外部厂商预设已加载：%s", ", ".join(loaded))
    except Exception:
        logger.exception("Failed to load external provider presets")

    yield

    # 关闭任务队列（taskiq）与 Redis
    from app.services.task_queue import close_queue
    try:
        await close_queue()
    except Exception:
        logger.warning("Failed to close task queue on shutdown", exc_info=True)
    # LLM 闸释放钩子：进程退出时归还仍持有的全局槽位。
    # 正常情况下 slot() 的 finally 已经释放，这里是崩溃/取消路径的兜底。
    try:
        await llm_gate.shutdown()
    except Exception:
        logger.warning("Failed to release LLM gate slots on shutdown", exc_info=True)

    # 关闭所有缓存 agent 的 LLM 网关连接池（§5.2）。
    # 正常情况下淘汰钩子会关，但进程退出时缓存里还有存活 agent ——
    # 不显式关就靠 GC，httpx.AsyncClient 的连接与 SSL 上下文会拖到
    # 解释器退出，容器里表现为"优雅停止超时后被 SIGKILL"。
    try:
        from app.services.agent.service import get_agent_service

        _svc = get_agent_service()
        _closed = 0
        for _key, _agent in list(getattr(_svc, "_agents", {}).items()):
            _aclose = getattr(getattr(_agent, "llm", None), "aclose", None)
            if _aclose is None:
                continue
            try:
                await _aclose()
                _closed += 1
            except Exception:  # noqa: BLE001 —— 单个关闭失败不阻断其余
                logger.debug("关闭 agent 网关失败", exc_info=True)
        if _closed:
            logger.info("shutdown: closed %d cached agent LLM gateways", _closed)
    except Exception:  # noqa: BLE001 —— 关闭失败不该阻断进程退出
        logger.warning("Failed to close cached agent gateways on shutdown", exc_info=True)
    from app.services.otel_service import shutdown_otel
    try:
        shutdown_otel()
    except Exception:
        logger.warning("Failed to flush OTel spans on shutdown", exc_info=True)
    from app.services.permission_service import stop_policy_listener
    try:
        await stop_policy_listener()
    except Exception:
        logger.warning("Failed to stop policy listener on shutdown", exc_info=True)
    from app.services.agent.checkpointer import close_async_checkpointers
    try:
        await close_async_checkpointers()
    except Exception:
        logger.warning("Failed to close checkpointers on shutdown", exc_info=True)
    await close_redis()


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="AgenticOS 的 FastAPI 后端服务。",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.get_cors_allow_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(IntegrityError)
async def integrity_error_handler(_request: Request, exc: IntegrityError) -> JSONResponse:
    return JSONResponse(
        status_code=409,
        content={"detail": "Resource already exists or conflicts with existing data."},
    )


@app.exception_handler(OperationalError)
async def operational_error_handler(_request: Request, exc: OperationalError) -> JSONResponse:
    return JSONResponse(
        status_code=500,
        content={"detail": "A database error occurred. Please try again later."},
    )


@app.exception_handler(ValueError)
async def value_error_handler(_request: Request, exc: ValueError) -> JSONResponse:
    return JSONResponse(
        status_code=400,
        content={"detail": str(exc)},
    )


@app.middleware("http")
async def limit_request_size(request: Request, call_next):
    max_size = 32 * 1024 * 1024  # 32 MB
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            parsed_len = int(content_length)
        except ValueError:
            return JSONResponse(status_code=400, content={"detail": "Invalid Content-Length header."})
        if parsed_len > max_size:
            return JSONResponse(
                status_code=413,
                content={"detail": "Request body too large."},
            )
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return response


@app.middleware("http")
async def request_log_context(request: Request, call_next):
    """结构化日志上下文（横切 2.4）：每请求绑定 request_id/path，
    响应头回传 X-Request-ID —— 排障时用户报障带这个 id，
    grep 一次请求的全部日志（Agent 引擎 / 审批 / DB 层自动继承）。"""
    from app.core.log_context import bind_request_context, clear_request_context, new_request_id

    request_id = request.headers.get("x-request-id") or new_request_id()
    bind_request_context(request_id=request_id, path=request.url.path)
    try:
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response
    finally:
        # contextvar 所在线程会被复用，必须清掉，否则下一个请求读到脏字段
        clear_request_context()


app.include_router(api_router, prefix=settings.api_v1_prefix)

# 短链：/s/<code> 挂在应用根（不经 /api/v1 前缀），nginx 直接把 /s/ 反代到这里
from app.api.v1.endpoints.shortlinks import router as shortlinks_router  # noqa: E402

app.include_router(shortlinks_router)

# 文件型作品发布（PPT / 文档 / 表格）—— 端点自带完整路径，同样挂在应用根
from app.api.v1.endpoints.published_items import router as published_items_router  # noqa: E402

app.include_router(published_items_router)

# 网站应用化静态 SDK（/sdk/agenticos.js，生成站点 <script> 直接引用）—— 挂应用根
from app.api.v1.endpoints.app_platform import sdk_router as app_platform_sdk_router  # noqa: E402

app.include_router(app_platform_sdk_router)

# OpenAI 兼容上游网关 /v1/*（外部软件用 sk-agenticos-* 调用）
from app.api.gateway_v1 import router as gateway_v1_router
from app.api.gateway_multi import router as gateway_multi_router

app.include_router(gateway_v1_router)
# 多协议网关：Anthropic Messages / OpenAI Responses / Embeddings / Images。
# 与 gateway_v1 共用 /v1 前缀，路径不重叠。
app.include_router(gateway_multi_router)


# 静态文件服务：网站预览
# 挂载 data/websites 和 data/nginx-serve 目录，用于预览已构建的网站
from fastapi.staticfiles import StaticFiles
from app.core.data_path import DATA_DIR

_websites_dir = DATA_DIR / "websites"
_nginx_serve_dir = DATA_DIR / "nginx-serve"

# 确保目录存在
_websites_dir.mkdir(parents=True, exist_ok=True)
_nginx_serve_dir.mkdir(parents=True, exist_ok=True)

# 挂载网站预览服务
# 访问 /sites/{project_slug}/ 直接预览已部署站点（html=True 支持目录级 index.html，
# 与生产 nginx 的 try_files $uri $uri/ 行为对齐；否则本地 dev 打开目录 URL 会 404）
app.mount("/sites", StaticFiles(directory=str(_nginx_serve_dir), html=True), name="sites")
# 访问 /preview/{project_slug}/dist/index.html 预览构建中的网站
app.mount("/preview", StaticFiles(directory=str(_websites_dir), html=True), name="preview")


@app.get("/", tags=["元信息"])
def read_root() -> dict[str, str]:
    return {
        "message": f"{settings.app_name} 服务运行中",
        "docs_url": "/docs",
        "environment": settings.environment,
    }
# Force reload
