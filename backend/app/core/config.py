from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# SOPS 加密配置先于 Settings 读取 env（战线 D：密钥不落明文盘/仓库）。
# 未配置 SOPS_FILE 时完全 no-op（默认部署零影响）。
try:
    from app.core.secret_loader import load_sops_secrets

    load_sops_secrets()
except Exception:  # noqa: BLE001 —— 密钥层任何异常都不阻断启动（已 CRITICAL 告警）
    pass

PROJECT_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    app_name: str = "AgenticOS API"
    app_version: str = "0.1.0"
    environment: str = "development"
    api_v1_prefix: str = "/api/v1"
    cors_allow_origins: str = "http://127.0.0.1:3000,http://localhost:3000,http://127.0.0.1:3001,http://localhost:3001"
    openai_api_key: str | None = Field(default=None, validation_alias="OPENAI_API_KEY")
    openai_base_url: str | None = Field(default=None, validation_alias="OPENAI_BASE_URL")
    openai_model: str = Field(default="gpt-5.4", validation_alias="OPENAI_MODEL")
    agent_system_prompt: str = "你是 AgenticOS 的 AI 助手。"
    # 单轮对话允许的最大 LLM 调用步数（即 ReAct 循环上限）。
    # 一轮里模型每输出一次 tool_calls 算一步。10 太紧：实测 82 个会话里有
    # 3 轮正好卡在 10 步被截断，复杂任务（查资料 → 写文件 → 建表 → 校验）
    # 经常需要 15~20 步。给到 30，让模型自己判断何时收尾。
    # OpenTelemetry 纯库埋点（战线 D，3F.0）：span 写自家 otel_spans 表 +
    # 沿用 traces 展示；默认关闭，启用零外部依赖（不接 Langfuse/不部署 collector）。
    otel_enabled: bool = Field(default=False, validation_alias="OTEL_ENABLED")
    # 沙箱隔离后端（战线 B，总方案 5.2「安全底线」）：auto（默认，检测到
    # nsjail/bwrap 且为 Linux 时启用真隔离，否则正则黑名单档）/ none（仅
    # 正则黑名单）/ nsjail / bubblewrap。命令黑名单在所有模式下都保留
    # （纵深防御），真隔离只在 Linux 容器/服务器生效。
    sandbox_backend: str = Field(default="auto", validation_alias="SANDBOX_BACKEND")
    # 个人搜索引擎（Nogon，原 Hister）服务端集成：数据集中存在服务端 Nogon 实例，
    # 开启 server.proxy_auth_header 多用户模式后由后端注入当前登录用户的固定身份头，
    # Nogon 强制按用户隔离索引。留空表示未启用（AI 调用搜索工具会收到明确的未启用提示）。
    nogon_server_url: str = Field(default="", validation_alias="NOGON_SERVER_URL")
    nogon_proxy_auth_header: str = Field(default="X-AgenticOS-User", validation_alias="NOGON_PROXY_AUTH_HEADER")
    nogon_timeout_seconds: float = Field(default=25.0, validation_alias="NOGON_TIMEOUT_SECONDS")
    # `agent_engine` 字段已删除（2026-12-04，§5.1）：wuwei 退役后
    # langgraph 是唯一引擎，工厂早已不分支，字段只剩"兼容旧环境变量"。
    # `extra="ignore"` 保证存量 .env 里的 AGENT_ENGINE 不会导致启动失败。
    agent_max_steps: int = Field(default=30, validation_alias="AGENT_MAX_STEPS")
    # 公开聊天页（/app/{slug}）的匿名会话 token 签名密钥。
    # 为空时回退到 auth_secret_key 并告警 —— 生产环境应配独立密钥，
    # 否则登录令牌与公开会话令牌共用一把钥匙，泄露会同时波及两处。
    public_session_secret: str = Field(default="", validation_alias="PUBLIC_SESSION_SECRET")
    agent_max_tokens: int = 65536
    agent_parallel_tool_calls: bool = False
    llm_timeout: int = Field(default=300, validation_alias="LLM_TIMEOUT")
    # Run 级预算断路器（wuwei BudgetMiddleware，装配在 _build_middleware_stack）。
    #
    # 与 quota_service 的每日 token 配额是两个维度：那是「用户 × 天」的累计
    # 上限（默认关闭）；这是「单次运行中」的防失控 —— 一个长任务在
    # 反复重试/绕圈时可能烧掉预估 10-20 倍的 token，预算断路能在单轮里
    # 把它拦住。默认 None 不启用（不改变既有部署行为），管理员按需开启：
    #
    # - max_tokens 计的是 usage_total（prompt+completion 累计，含每步重复
    #   携带的上下文），不是单次回复的输出上限（那是 agent_max_tokens）。
    # - 模型不返回 usage 时（usage_available=False），token/成本预算会直接
    #   触发预算耗尽 —— wuwei 的显式语义：不可靠的预算宁可不执行。所以
    #   只在模型稳定回传 usage 时启用 token/成本档。
    # - 软阈值（80%）只记 WARNING；硬阈值按 on_exhausted 抛 BudgetExhausted，
    #   上游 runner 会把异常转成 SSE error 事件（error_type=BudgetExhausted），
    #   已生成内容照常落库，前端表现为一轮带错误说明的结束。
    agent_budget_max_tokens: int | None = Field(
        default=None, validation_alias="AGENT_BUDGET_MAX_TOKENS"
    )
    agent_budget_max_cost_usd: float | None = Field(
        default=None, validation_alias="AGENT_BUDGET_MAX_COST_USD"
    )
    agent_budget_on_exhausted: str = Field(
        default="abort", validation_alias="AGENT_BUDGET_ON_EXHAUSTED"
    )
    # 智能体流式端点（POST /agent/stream）的每用户固定窗口限流。
    #
    # llm_gate 是全站「同时最多多少路 LLM」的并发闸；这里管的是单个用户
    # 刷运行的频率 —— 脚本狂发会把并发配额全部占满，其他用户被饿死。
    # 窗口内第 limit+1 次起返回 429（Retry-After）。管理员豁免；limit<=0 关闭。
    agent_stream_rate_limit: int = Field(
        default=30, validation_alias="AGENT_STREAM_RATE_LIMIT"
    )
    agent_stream_rate_window_seconds: int = Field(
        default=300, validation_alias="AGENT_STREAM_RATE_WINDOW_SECONDS"
    )
    # PPT 最少页数门槛。
    #
    # 原实现把「< 3 页」硬编码在 4 处（validate_svg_slides、create_from_slides_dir、
    # 质量门、unified_checker），导致「做一页封面」这种合理请求也会被判失败。
    # 现在统一走这个配置：默认 1（允许单页），需要正式 deck 时由管理员调高。
    ppt_min_slides: int = Field(default=1, ge=1, le=50, validation_alias="PPT_MIN_SLIDES")
    database_url: str = Field(default=f"sqlite:///{PROJECT_ROOT / 'data' / 'agenticos.db'}", validation_alias="DATABASE_URL")
    # MySQL 连接池分级（M6-A1）：常驻连接 / 溢出上限 / 回收秒数
    db_pool_size: int = Field(default=10, validation_alias="DB_POOL_SIZE")
    db_max_overflow: int = Field(default=20, validation_alias="DB_MAX_OVERFLOW")
    db_pool_recycle: int = Field(default=1800, validation_alias="DB_POOL_RECYCLE")
    # LLM 全局并发闸（M6-A5）：跨实例共享计数，Redis 不可用时退化为本地信号量
    llm_gate_enabled: bool = Field(default=True, validation_alias="LLM_GATE_ENABLED")
    llm_gate_max_concurrency: int = Field(default=60, validation_alias="LLM_GATE_MAX_CONCURRENCY")
    llm_gate_lease_seconds: int = Field(default=300, validation_alias="LLM_GATE_LEASE_SECONDS")
    llm_gate_wait_seconds: float = Field(default=120.0, validation_alias="LLM_GATE_WAIT_SECONDS")
    # 压测/联调用 LLM mock：开启后 orchestrator 不调用真实 LLM（默认关闭）
    llm_mock_enabled: bool = Field(default=False, validation_alias="LLM_MOCK_ENABLED")
    # ------------------------------------------------------------------
    # AI 提供商（企业网关类，Cookie 认证）
    # ------------------------------------------------------------------
    # 生效提供商是 Cookie 类但登录态不可用时，是否回落环境变量配置。
    # 开着能保证「Cookie 过期」不会让全站对话直接不可用；关掉则宁可报错，
    # 适合要求「必须走企业网关、不允许流量外溢」的部署。
    llm_provider_fallback_to_env: bool = Field(
        default=True, validation_alias="LLM_PROVIDER_FALLBACK_TO_ENV"
    )
    # 账号池轮换窗口（秒）：企业网关的 Agent 缓存每过这么久重建一次，
    # 重建时会借到另一个账号，从而把配额摊到多个号上。
    #
    # 为什么需要：Cookie 是构建时注入 client 的 default_headers，换号必须
    # 重建网关；而 Agent 缓存是 1 小时 TTLCache，不设窗口的话同一个号会被
    # 用满一小时，摊配额等于失效。
    llm_credential_rotation_seconds: int = Field(
        default=300, validation_alias="LLM_CREDENTIAL_ROTATION_SECONDS"
    )
    # Cookie 过期前多久开始重新登录（定时任务据此提前换新，而不是等失效）
    llm_provider_cookie_refresh_buffer_hours: int = Field(
        default=2, validation_alias="LLM_PROVIDER_COOKIE_REFRESH_BUFFER_HOURS"
    )
    # 上游没给出可信过期时间时，按这个时长保守估计
    llm_provider_cookie_default_ttl_hours: int = Field(
        default=24, validation_alias="LLM_PROVIDER_COOKIE_DEFAULT_TTL_HOURS"
    )
    # 自动登录（Playwright）单次总超时
    llm_provider_auto_login_timeout_seconds: float = Field(
        default=90.0, validation_alias="LLM_PROVIDER_AUTO_LOGIN_TIMEOUT_SECONDS"
    )
    # 登录宽限期：用户刚登录、本人企业网关 Cookie 还在自动登录途中时，
    # 允许短暂借用共享池账号，避免「一登录就发消息」直接报登录态不可用。
    # 0 = 关闭回落（严格审计隔离）。到期后仍走本人凭据，不会长期顶替。
    llm_cookie_login_grace_seconds: int = Field(
        default=600, validation_alias="LLM_COOKIE_LOGIN_GRACE_SECONDS"
    )
    # 流式请求的尝试次数。wuwei 只对非流式做了重试，流式失败会直接抛给用户，
    # 而界面走的就是流式。1 表示不重试；只在「还没吐出任何内容」时才重试，
    # 避免用户看到半句话被重来一遍、工具被重复执行。
    llm_stream_retry_attempts: int = Field(
        default=2, ge=1, le=5, validation_alias="LLM_STREAM_RETRY_ATTEMPTS"
    )
    # 浏览器可执行文件路径；不设则用 playwright 自带 Chromium
    playwright_chromium_path: str = Field(
        default="", validation_alias="PLAYWRIGHT_CHROMIUM_PATH"
    )
    # ── 内网爬虫 / 无头浏览器 ──────────────────────────────────────────
    # 内网爬虫是**独立进程**（独立镜像，见 deploy/intranet/），主项目只
    # 通过 HTTP 调用它。没配下面这些变量时，内网工具一律返回
    # 「服务未启用」—— 这样外网部署的行为与之前完全一致。
    intranet_service_url: str = Field(default="", validation_alias="INTRANET_SERVICE_URL")
    intranet_service_token: str = Field(default="", validation_alias="INTRANET_SERVICE_TOKEN")
    # 允许访问的网段（CIDR 逗号分隔）。留空 = **禁止所有出网**。
    # 这是 SSRF 防护的核心：内网爬虫的本质就是让服务器访问任意地址。
    intranet_allowed_cidrs: str = Field(default="", validation_alias="INTRANET_ALLOWED_CIDRS")
    # 出网白名单（域名或 CIDR）。默认空 = 内网爬虫不能访问外网，
    # 防止内网部署的实例被当成外网跳板。
    intranet_egress_allowlist: str = Field(default="", validation_alias="INTRANET_EGRESS_ALLOWLIST")
    intranet_request_timeout: int = Field(
        default=30, ge=1, le=300, validation_alias="INTRANET_REQUEST_TIMEOUT"
    )
    # dashboard 统计缓存 TTL 秒（M6-A4）
    dashboard_cache_ttl: int = Field(default=30, validation_alias="DASHBOARD_CACHE_TTL")
    skill_storage_dir: str = Field(
        default=str(PROJECT_ROOT / "data" / "skills"),
        validation_alias="SKILL_STORAGE_DIR",
    )
    # `context_compression_enabled` 已删除（2026-12-04，§5.1）：
    # 它只进 agent 缓存键，**不改变任何行为** —— 压缩由 DeepAgents 的
    # SummarizationMiddleware 承担（create_deep_agent 默认启用），
    # 不受这个开关控制。设为 False 不会停用压缩，纯属误导。
    # `context_keep_recent_turns` 保留：orchestrator 的 `load(tail=...)` 在用。
    context_compress_after_turns: int = 16
    context_keep_recent_turns: int = 6
    # 模型上下文窗口大小（token）。用于：
    #   1. 压缩中间件按比例触发（占窗口 75% 时强制压缩）
    #   2. 给客户端返回「当前占用 / 总窗口」，让它知道还能聊多久
    #
    # 默认 128000 覆盖主流大模型；小窗口模型（如 32k）应显式配小，
    # 否则压缩永远等不到、客户端也看不到真实余量。
    context_window_tokens: int = Field(
        default=128000, validation_alias="CONTEXT_WINDOW_TOKENS"
    )
    # 每轮对话折算的 token 数（用于把「N 轮后压缩」换算成 token 阈值）。
    #
    # 原实现硬编码 500，实测短对话每轮只有 ~22 tokens，导致配 16 轮
    # 实际要 174 轮才压缩 —— 压缩形同虚设。
    # 200 是中文对话的经验值（一轮问答通常 100~400 tokens）。
    context_tokens_per_turn: int = Field(
        default=200, validation_alias="CONTEXT_TOKENS_PER_TURN"
    )
    # 按用户每日 Token 配额（input+output 合计）。0 = 不限制。
    # 管理员不受限；超限在请求入口拒绝（零上游成本），错误信息带已用/上限。
    # 上游配额被单用户烧光的事故（Trae CN 429）是这条配置的直接动因。
    user_daily_token_quota: int = Field(
        default=0, validation_alias="USER_DAILY_TOKEN_QUOTA"
    )
    hitl_enabled: bool = True
    hitl_require_approval_tools: str = "file_to_md,run_skill_python_script"
    hitl_timeout_seconds: int = 300
    auth_secret_key: str = Field(default="", validation_alias="AUTH_SECRET_KEY")
    auth_token_expire_minutes: int = Field(default=60 * 24, validation_alias="AUTH_TOKEN_EXPIRE_MINUTES")
    auth_rate_limit_max_attempts: int = Field(default=5, validation_alias="AUTH_RATE_LIMIT_MAX_ATTEMPTS")
    auth_rate_limit_window_seconds: int = Field(default=600, validation_alias="AUTH_RATE_LIMIT_WINDOW_SECONDS")
    auth_rate_limit_block_seconds: int = Field(default=900, validation_alias="AUTH_RATE_LIMIT_BLOCK_SECONDS")

    # 异步子代理配置
    async_sub_agents_enabled: bool = Field(default=True, validation_alias="ASYNC_SUB_AGENTS_ENABLED")
    # LangGraph checkpointer：默认**关闭**（决策 3，2026-12-04）。
    # 原因：全仓无任何 aget_state / adelete_thread / interrupt_on 恢复的
    # 消费者 —— 它每步写一次 data/checkpoints.sqlite、保存完整对话副本，
    # 却从不读取；删会话也不清它（隐私残留）。自研 session 才是产品历史源。
    # 保留代码与开关（万一将来真要做 time-travel 可重新开启），但默认不再写盘。
    langgraph_checkpointer_enabled: bool = Field(
        default=False, validation_alias="LANGGRAPH_CHECKPOINTER_ENABLED"
    )
    langgraph_checkpoint_db: str = Field(
        default="", validation_alias="LANGGRAPH_CHECKPOINT_DB"
    )
    # DeepAgents RubricMiddleware（在线自评估达标循环）：默认关闭。
    # 开启后 agent 结束前会调用独立 grader 按 rubric 打分，不达标则续跑
    # （额外 LLM 成本 + 延迟，且会产生 rubric_evaluation_end 事件）。
    deepagents_rubric_enabled: bool = Field(
        default=False, validation_alias="DEEPAGENTS_RUBRIC_ENABLED"
    )
    deepagents_rubric_max_iterations: int = Field(
        default=2, validation_alias="DEEPAGENTS_RUBRIC_MAX_ITERATIONS"
    )

    # Redis 配置（留空则使用内存 fallback）
    redis_url: str = Field(default="", validation_alias="REDIS_URL")
    redis_cluster: bool = Field(default=False, validation_alias="REDIS_CLUSTER")
    # 任务队列专用 Redis（taskiq）。
    #
    # 为什么队列要单独一个端点：taskiq 的 broker 用阻塞式 BLPOP 读队列，
    # 而业务缓存可能跑在 Redis Cluster 上 —— cluster 客户端对跨 slot 的
    # 多键操作与阻塞命令支持有限。给队列一个 standalone 端点最稳。
    # 留空则复用 REDIS_URL（单机部署）。
    #
    # **命名历史**（2026-12-04，§5.1）：这个字段原名 `arq_redis_url`
    # （env `ARQ_REDIS_URL`）—— arq 任务队列早已删除、换成 taskiq，但变量名
    # 一直沿用。现在规范名为 `TASK_QUEUE_REDIS_URL`，**同时接受旧名**
    # `ARQ_REDIS_URL` 作为别名：已有部署（`docker-compose.*.yml`、
    # `.env.offline.example` 共 4 处）继续可用，不会因为改名而连错 Redis。
    task_queue_redis_url: str = Field(
        default="",
        validation_alias=AliasChoices(
            "TASK_QUEUE_REDIS_URL",
            "ARQ_REDIS_URL",
        ),
    )

    @property
    def arq_redis_url(self) -> str:
        """向后兼容别名（旧代码/测试仍读这个名字）。

        Deprecated: 用 `task_queue_redis_url`。
        """
        return self.task_queue_redis_url

    # 外部系统凭据加密密钥（留空则从 AUTH_SECRET_KEY 派生）
    external_system_encryption_key: str = Field(default="", validation_alias="EXTERNAL_SYSTEM_ENCRYPTION_KEY")

    # 凭据代理 API 内部令牌（供爬虫平台等内部系统调用）
    credential_proxy_token: str = Field(default="", validation_alias="CREDENTIAL_PROXY_TOKEN")

    # Sesame 网关集成（LDAP 登录成功后自动同步账号密码到 sesame cookie 共享池）
    sesame_gateway_url: str = Field(default="", validation_alias="SESAME_GATEWAY_URL")
    sesame_internal_token: str = Field(default="", validation_alias="SESAME_INTERNAL_TOKEN")

    # LDAP 认证引导开关（完整配置在管理后台「系统设置 → LDAP」中维护）
    # 说明：仅保留此环境变量作为首次部署的引导开关；服务器地址、绑定账号、
    # 属性映射等均在后台配置（system_settings 表 ldap.* 键），支持连接测试。
    ldap_enabled: bool = Field(default=False, validation_alias="LDAP_ENABLED")

    # 系统通知邮箱配置（用于任务完成通知等系统邮件）
    notify_email_address: str = Field(default="", validation_alias="NOTIFY_EMAIL_ADDRESS")
    notify_email_password: str = Field(default="", validation_alias="NOTIFY_EMAIL_PASSWORD")
    # 通知邮件 SMTP 主机。必须显式配置（内网部署在 .env / compose 里指定），
    # 不再硬编码内网 IP——其他环境未配置时会静默超时，排障困难。
    notify_smtp_host: str = Field(default="", validation_alias="NOTIFY_SMTP_HOST")
    notify_smtp_port: int = Field(default=465, validation_alias="NOTIFY_SMTP_PORT")
    notify_smtp_ssl: bool = Field(default=True, validation_alias="NOTIFY_SMTP_SSL")
    notify_task_min_seconds: int = Field(default=120, validation_alias="NOTIFY_TASK_MIN_SECONDS")

    # 知识库向量召回（BM25 + 向量 双路 RRF）
    # 关掉开关或没配 OPENAI_API_KEY 时自动降级为纯 BM25，检索不报错
    knowledge_vector_enabled: bool = Field(default=True, validation_alias="KNOWLEDGE_VECTOR_ENABLED")
    knowledge_embedding_model: str = Field(
        default="text-embedding-3-small", validation_alias="KNOWLEDGE_EMBEDDING_MODEL"
    )
    knowledge_embedding_dimensions: int = Field(
        default=1536, validation_alias="KNOWLEDGE_EMBEDDING_DIMENSIONS"
    )
    knowledge_embedding_timeout_seconds: float = Field(
        default=20.0, validation_alias="KNOWLEDGE_EMBEDDING_TIMEOUT_SECONDS"
    )
    # embedding 独立端点：聊天模型和 embedding 常常不是同一家
    # （例如聊天走 DeepSeek，而 DeepSeek 没有 /embeddings 接口）。
    # 留空表示沿用 OPENAI_BASE_URL / OPENAI_API_KEY。
    knowledge_embedding_base_url: str = Field(
        default="", validation_alias="KNOWLEDGE_EMBEDDING_BASE_URL"
    )
    knowledge_embedding_api_key: str = Field(
        default="", validation_alias="KNOWLEDGE_EMBEDDING_API_KEY"
    )
    # 上游连续失败后的冷却时间：避免每次检索都白等一次网络超时/404
    knowledge_embedding_cooldown_seconds: float = Field(
        default=60.0, validation_alias="KNOWLEDGE_EMBEDDING_COOLDOWN_SECONDS"
    )
    # 向量召回的候选数（融合前截断）与最低相似度（低于视为未命中）
    knowledge_vector_top_k: int = Field(default=30, validation_alias="KNOWLEDGE_VECTOR_TOP_K")
    knowledge_vector_min_similarity: float = Field(
        default=0.2, validation_alias="KNOWLEDGE_VECTOR_MIN_SIMILARITY"
    )
    # 重建索引时每批提交的页面数（避免长事务）
    knowledge_reindex_batch_size: int = Field(default=20, validation_alias="KNOWLEDGE_REINDEX_BATCH_SIZE")
    # 段级切片：一页切成若干段，段级向量召回后聚合回页。
    # 页级向量会把长页的主题平均掉（几千字的 synthesis 页最明显），
    # 400 字上下是中文技术文档一段的典型长度，overlap 取 80 字避免
    # 句子被硬切断后两头都不命中。
    knowledge_chunk_size_chars: int = Field(default=400, validation_alias="KNOWLEDGE_CHUNK_SIZE_CHARS")
    knowledge_chunk_overlap_chars: int = Field(default=80, validation_alias="KNOWLEDGE_CHUNK_OVERLAP_CHARS")
    knowledge_chunk_min_chars: int = Field(default=40, validation_alias="KNOWLEDGE_CHUNK_MIN_CHARS")
    # 单页切片段数上限：防止极端长页（整本书）把向量化成本打爆
    knowledge_max_chunks_per_page: int = Field(default=60, validation_alias="KNOWLEDGE_MAX_CHUNKS_PER_PAGE")

    # 检索重排后端（战线 B4 自研归位）：heuristic=本地启发式四信号（原实现）；
    # flashrank=本地 ONNX cross-encoder（FlashRank，模型首次使用时自动下载并缓存）；
    # auto（默认）=尝试 FlashRank，模型加载失败（离线/缺依赖）自动降级 heuristic。
    knowledge_rerank_backend: str = Field(default="auto", validation_alias="KB_RERANK_BACKEND")
    # 送入 FlashRank 重排的候选上限（cross-encoder 有 p95 抖动，只对头部候选精排）
    knowledge_rerank_top_k: int = Field(default=20, validation_alias="KB_RERANK_TOP_K")
    # FlashRank 分数与启发式信号的融合权重（0~1）：final = w*flashrank + (1-w)*heuristic
    knowledge_rerank_flashrank_weight: float = Field(default=0.65, validation_alias="KB_RERANK_FLASHRANK_WEIGHT")

    # ── 本地（离线）嵌入模型 ─────────────────────────────────────────
    #
    # 留空 = 走远程 HTTP /embeddings（需要 KNOWLEDGE_EMBEDDING_API_KEY）。
    # 填了模型名 = 走本地 sentence-transformers，**完全不走网络**。
    #
    # 可以填 HuggingFace 模型名（BAAI/bge-m3），也可以填本地目录绝对路径
    # （离线环境先把模型下载下来）。后者不触发任何下载。
    #
    # 一旦启用本地模式，即使配了远程 Key 也不会用 —— 避免「以为在用
    # 本地模型，实际在花钱调 API」。
    knowledge_embedding_local_model: str = Field(
        default="", validation_alias="KNOWLEDGE_EMBEDDING_LOCAL_MODEL"
    )
    # 本地模型的向量维度。必须与模型真实输出一致，不一致会直接报错
    # （维度错了向量库里已有数据全部失效，静默截断比报错更难查）。
    knowledge_embedding_local_dimensions: int = Field(
        default=0, validation_alias="KNOWLEDGE_EMBEDDING_LOCAL_DIMENSIONS"
    )

    # 记忆系统（分层蒸馏 + 混合检索）
    memory_embedding_model: str = Field(default="text-embedding-3-small", validation_alias="MEMORY_EMBEDDING_MODEL")
    memory_embedding_dimensions: int = Field(default=1536, validation_alias="MEMORY_EMBEDDING_DIMENSIONS")
    memory_retrieval_char_budget: int = Field(default=2000, validation_alias="MEMORY_RETRIEVAL_CHAR_BUDGET")
    memory_l2_aggregate_turns: int = Field(default=6, validation_alias="MEMORY_L2_AGGREGATE_TURNS")
    memory_l3_persona_turns: int = Field(default=20, validation_alias="MEMORY_L3_PERSONA_TURNS")
    memory_vector_top_k: int = Field(default=10, validation_alias="MEMORY_VECTOR_TOP_K")
    memory_bm25_top_k: int = Field(default=10, validation_alias="MEMORY_BM25_TOP_K")
    memory_rrf_k: int = Field(default=60, validation_alias="MEMORY_RRF_K")

    # ── M6-C OIDC 单点登录（留空/关闭 = 不启用）────────────────────────────
    oidc_enabled: bool = Field(default=False, validation_alias="OIDC_ENABLED")
    # 形如 https://sso.example.com/realms/main（结尾不带 /）
    oidc_issuer: str = Field(default="", validation_alias="OIDC_ISSUER")
    oidc_client_id: str = Field(default="", validation_alias="OIDC_CLIENT_ID")
    oidc_client_secret: str = Field(default="", validation_alias="OIDC_CLIENT_SECRET")
    # 留空时由请求的 origin 推导（须与 IdP 侧登记的 redirect_uri 完全一致）
    oidc_redirect_uri: str = Field(default="", validation_alias="OIDC_REDIRECT_URI")
    oidc_scopes: str = Field(default="openid profile email", validation_alias="OIDC_SCOPES")
    # IdP 角色映射：只接受该白名单内的角色，防止 IdP 侧误配置直接下发 admin
    # OIDC 用户名/邮箱的本地域后缀（claims 里只有裸工号时补全）
    oidc_email_domain: str = Field(default="", validation_alias="OIDC_EMAIL_DOMAIN")

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / "backend" / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    def get_cors_allow_origins(self) -> list[str]:
        return [origin.strip() for origin in self.cors_allow_origins.split(",") if origin.strip()]

    def get_skill_storage_dir(self) -> Path:
        return Path(self.skill_storage_dir).expanduser().resolve()


def _load_or_create_auth_secret() -> tuple[str, bool]:
    """未配置 AUTH_SECRET_KEY 时，从持久化文件读取/生成密钥。

    - 优先读取 data/.auth_secret（多进程共享，重启不变）；
    - 不存在则生成并以 O_EXCL 原子创建（0600），避免多进程竞态各生成一份；
    - 文件不可写时回退为进程内随机密钥（重启会变化，仅开发环境可用）。

    Returns:
        (secret, from_file) — from_file=True 表示已持久化，多进程一致。
    """
    import logging
    import os
    import secrets

    logger = logging.getLogger("config")
    secret_path = PROJECT_ROOT / "data" / ".auth_secret"

    try:
        if secret_path.exists():
            existing = secret_path.read_text(encoding="utf-8").strip()
            if existing:
                return existing, True
    except OSError as exc:
        logger.warning("读取 %s 失败: %s", secret_path, exc)

    secret = secrets.token_hex(32)
    try:
        secret_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            # 0600：仅属主可读写；O_EXCL 保证并发下只有一个进程创建成功
            fd = os.open(str(secret_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(secret + "\n")
        except FileExistsError:
            # 另一进程刚创建 → 使用其内容，保证多进程密钥一致
            concurrent = secret_path.read_text(encoding="utf-8").strip()
            if concurrent:
                return concurrent, True
        try:
            os.chmod(str(secret_path), 0o600)
        except OSError:
            pass  # Windows/受限文件系统上 chmod 可能不生效
        return secret, True
    except OSError as exc:
        logger.warning(
            "无法持久化 AUTH_SECRET_KEY 到 %s (%s)，将使用临时随机密钥（重启后失效）。"
            "生产环境请务必在 .env 中配置 AUTH_SECRET_KEY。",
            secret_path,
            exc,
        )
        return secret, False


@lru_cache
def get_settings() -> Settings:
    import logging

    settings = Settings()
    # 先校验、后派生：派生逻辑只在非生产兜底，生产环境必须在派生发生前就失败，
    # 否则会被派生出来的临时密钥掩盖「其实没配」的事实。
    _assert_production_secrets(settings)
    if not settings.auth_secret_key:
        secret, from_file = _load_or_create_auth_secret()
        settings.auth_secret_key = secret
        logger = logging.getLogger("config")
        if from_file:
            logger.warning(
                "AUTH_SECRET_KEY 未设置，已从 data/.auth_secret 加载/生成持久化密钥。"
                "生产环境仍强烈建议在 .env 中显式配置 AUTH_SECRET_KEY。"
            )
        else:
            logger.warning(
                "AUTH_SECRET_KEY 未设置且无法持久化，已自动生成临时随机密钥"
                "（重启后会变化，已有会话/加密数据将失效）。"
                "生产环境必须在 .env 中设置 AUTH_SECRET_KEY。"
            )

    # 密钥用途分离：AUTH_SECRET_KEY 是 JWT 签名密钥，不应同时充当外部系统
    # 凭据的加密根密钥（泄露即全部凭据泄露）。生产环境强制显式分离。
    env = (settings.environment or "").strip().lower()
    if env in {"production", "prod"} and not (
        settings.external_system_encryption_key or ""
    ).strip():
        raise RuntimeError(
            "生产环境必须显式配置 EXTERNAL_SYSTEM_ENCRYPTION_KEY（与 AUTH_SECRET_KEY 分离），"
            "用于外部系统凭据的 Fernet 加密。请在 .env 中设置后重启。"
        )
    if not (settings.external_system_encryption_key or "").strip():
        logging.getLogger("config").warning(
            "EXTERNAL_SYSTEM_ENCRYPTION_KEY 未设置，外部系统凭据加密密钥将由 "
            "AUTH_SECRET_KEY 派生（仅限开发环境）。生产环境必须显式分离。"
        )
    return settings


# ENVIRONMENT=production 时必须显式提供的密钥。
# 元组含义：(settings 属性, .env 变量名, 为什么必须显式给出)
_REQUIRED_PRODUCTION_SECRETS: tuple[tuple[str, str, str], ...] = (
    (
        "auth_secret_key",
        "AUTH_SECRET_KEY",
        "签发/校验本系统 JWT；留空时只会从 data/.auth_secret 派生，"
        "容器重建即失效（所有会话被登出）",
    ),
    (
        "external_system_encryption_key",
        "EXTERNAL_SYSTEM_ENCRYPTION_KEY",
        "加密外部系统凭据；留空时从 AUTH_SECRET_KEY 派生，"
        "轮换 JWT 密钥会连带让已存凭据无法解密",
    ),
)


# 示例 .env 里的占位串 / 短密钥在生产环境一律拒绝：
# 抄示例就上生产会让 JWT 签名密钥全网皆知。
_PLACEHOLDER_SECRETS: frozenset[str] = frozenset({
    "change-this-to-a-long-random-secret",
    "change-me-generate-your-own-with-python-c-import-secrets-print-secrets-token_urlsafe-48",
    "change-me",
    "changeme",
    "secret",
    "your-secret-key",
    "sk-your-api-key-here",
})


def _assert_production_secrets(settings: Settings) -> None:
    """生产环境启动即失败：关键密钥留空或为占位串都不允许。

    派生行为只在非生产保留（开发机免配置、测试不依赖 .env）。
    容器化部署建议改用 docker secrets / K8s Secret 注入同名环境变量。

    Raises:
        RuntimeError: ENVIRONMENT 为 production/prod 且有密钥缺失或为占位串。
    """
    if settings.environment.strip().lower() not in {"production", "prod"}:
        return

    missing = []
    for attr, env_name, why in _REQUIRED_PRODUCTION_SECRETS:
        value = (getattr(settings, attr, "") or "").strip()
        if not value:
            missing.append(f"{env_name}（{why}）")
        elif value.lower() in _PLACEHOLDER_SECRETS or len(value) < 32:
            missing.append(
                f"{env_name}（不能是示例占位串或短于 32 字符；"
                "用 python -c \"import secrets; print(secrets.token_urlsafe(48))\" 生成）"
            )
    if missing:
        raise RuntimeError(
            "ENVIRONMENT=production 但以下密钥未正确配置，拒绝启动：\n  - "
            + "\n  - ".join(missing)
            + "\n请在 backend/.env（参见 backend/.env.example 的 SECURITY 段）或容器环境变量中显式设置；"
            "生产部署建议改用 docker secrets / K8s Secret 注入。"
        )
