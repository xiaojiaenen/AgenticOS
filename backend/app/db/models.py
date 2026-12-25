from datetime import datetime
from uuid import uuid4

from sqlalchemy import JSON, false, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator
from sqlalchemy.dialects.mysql import LONGTEXT

from app.core.timezone import APP_TIMEZONE, app_now, to_app_timezone


class AppDateTime(TypeDecorator):
    impl = DateTime
    cache_ok = True

    def __init__(self) -> None:
        super().__init__(timezone=True)

    def process_bind_param(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None

        normalized = to_app_timezone(value)
        if dialect.name == "sqlite":
            return normalized.replace(tzinfo=None)
        return normalized

    def process_result_value(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=APP_TIMEZONE)
        return value.astimezone(APP_TIMEZONE)


class TimestampMixin:
    """时间戳列（全表都需要）。

    `created_at` / `updated_at` 是通用需求：排序、统计、报表、审计到处在用，
    所以挂在 `Base` 上让所有模型自动获得。
    """

    created_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True)


class AuditColumnsMixin(TimestampMixin):
    """软删除 + 操作者审计列（**只给业务实体**，不再全表挂载）。

    继承 `TimestampMixin` 所以时间戳列仍齐全；额外提供：
    - ``created_by`` / ``updated_by``：谁创建/谁最后改
    - ``deleted_at``（NULL = 未删除）/ ``deleted_by``：软删除

    **使用方式**：`class XxxModel(AuditColumnsMixin, Base)`（mixin 在前）。

    **谁需要它**：回收站覆盖的 8 个实体 + 软删业务实体（共 11 个），
    清单见 `tests/test_audit_columns.py::REQUIRED_SOFT_DELETE_MODELS`。
    其余 52 张表（消息、日志、trace、关联表、span…）不需要 —— 它们
    从不软删，也从不记录操作者。

    **查询层**：`db/session.py` 的全局过滤按**实体逐个**应用
    `with_loader_criteria`（因为 `Base` 不再有 `deleted_at`），
    只对有该列的模型生效。

    **历史**：2026-12-04 做过两次尝试。第一次拆分后 50 个测试报
    `no column named created_by`，原因是统计只搜了 `.created_by`
    属性访问，漏掉了 19 个模型**类体里显式声明**的审计列。第二次
    扫描覆盖「属性访问 + 关键字参数 + 类体声明」三种形态，确认
    只有 11 个模型真正需要 mixin，拆分才成立。
    """

    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True, index=True)
    deleted_by: Mapped[int | None] = mapped_column(Integer, nullable=True)


class Base(TimestampMixin, DeclarativeBase):
    """全表基类：只带时间戳。

    软删/操作者列由 `AuditColumnsMixin` 按需提供 —— 52 张表不需要它们。
    """


class UserModel(AuditColumnsMixin, Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(32), default="user", index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    auth_source: Mapped[str] = mapped_column(String(32), default="local", server_default="local")
    # 最近一次通过鉴权的时间（get_current_user 心跳刷新）。用于「最近活跃」
    # 展示与用户分析；「当前在线」另走 Redis 5 分钟心跳（cache_service）。
    last_active_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class UserRoleModel(AuditColumnsMixin, Base):
    """用户 ↔ 角色 多对多关联（支持一个用户拥有多个角色）。

    ``users.role`` 保留为「主角色」以兼容现有代码与旧数据；本表存**额外**
    角色。判定时取主角色 + 本表所有角色的权限并集。这样：
    - 存量用户不迁移（主角色照常工作）；
    - 新 UI 给用户加角色时往本表写，不影响主角色字段。
    """

    __tablename__ = "user_roles"
    __table_args__ = (UniqueConstraint("user_id", "role_slug", name="uq_user_roles"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    role_slug: Mapped[str] = mapped_column(String(64), index=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)


class UserEmailCredentialsModel(Base):
    __tablename__ = "user_email_credentials"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True, index=True)
    email_address: Mapped[str] = mapped_column(String(255))
    # 可空：0004 迁移会把明文残留置 NULL 清除；声明 NOT NULL 会让该迁移
    # 在有存量的库上撞约束（见 0041_email_credential_nullable 迁移）。
    password: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="已弃用，使用 password_encrypted")
    password_encrypted: Mapped[str | None] = mapped_column(String(1024), nullable=True, comment="Fernet 加密的密码")
    imap_host: Mapped[str] = mapped_column(String(255))
    imap_port: Mapped[int] = mapped_column(Integer)
    imap_ssl: Mapped[bool] = mapped_column(Boolean)
    smtp_host: Mapped[str] = mapped_column(String(255))
    smtp_port: Mapped[int] = mapped_column(Integer)
    smtp_ssl: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class AuthSessionModel(Base):
    __tablename__ = "auth_sessions"

    session_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    expires_at: Mapped[datetime] = mapped_column(AppDateTime(), index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)
    last_seen_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class AgentSessionModel(Base):
    __tablename__ = "agent_sessions"
    # M6-A3：会话列表按 user_id 过滤 + updated_at 倒序（list_user_sessions），
    # 复合索引让过滤与排序共用一次索引扫描；user_id 单列索引保留不动
    __table_args__ = (Index("ix_agent_sessions_user_updated", "user_id", "updated_at"),)

    session_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    agent_profile_id: Mapped[int | None] = mapped_column(ForeignKey("agent_profiles.id", ondelete="SET NULL"), nullable=True, index=True)
    system_prompt: Mapped[str] = mapped_column(Text)
    max_steps: Mapped[int] = mapped_column(Integer, default=10)
    parallel_tool_calls: Mapped[bool] = mapped_column(Boolean, default=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[str] = mapped_column(Text, default="{}")
    last_usage_json: Mapped[str] = mapped_column(Text, default="{}")
    last_latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    last_llm_calls: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, index=True)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now, index=True)


class AgentUsageEventModel(Base):
    __tablename__ = "agent_usage_events"
    # dashboard 核心查询（按用户/会话聚合 + 按时间窗口扫描）复合索引。
    #
    # 注意：这里曾经写了两组 ``__table_args__``（``ix_agent_usage_events_*`` 与
    # ``ix_usage_*``，字段完全相同）。Python 类里后定义的属性直接覆盖前面的，
    # 结果是第一组在 ORM 侧完全失效 —— 改它不会产生任何效果，也不报错。
    # 现在合并成一组；DB 里那对重复索引由迁移 0014 清掉。
    __table_args__ = (
        Index("ix_agent_usage_events_user_created", "user_id", "created_at"),
        Index("ix_agent_usage_events_session_created", "session_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    agent_profile_id: Mapped[int | None] = mapped_column(ForeignKey("agent_profiles.id", ondelete="SET NULL"), nullable=True, index=True)
    session_id: Mapped[str] = mapped_column(String(128), index=True)
    model_name: Mapped[str] = mapped_column(String(128), index=True)
    response_mode: Mapped[str] = mapped_column(String(32), default="general", index=True)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)
    llm_calls: Mapped[int] = mapped_column(Integer, default=0)
    tool_calls: Mapped[int] = mapped_column(Integer, default=0)
    tool_names_json: Mapped[str] = mapped_column(Text, default="[]")
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)

    # ── 审计维度：这次请求实际走了哪条路由 ──
    # 这些列**只用于审计**，不参与用量归属。归属永远是 ``user_id``（发起人）：
    # 凭据是系统级共享池，一个号被多人共用，按账号统计出来的 token 数对谁
    # 都不成立。放在同一行只是为了让「谁用的 / 走的哪条凭据 / 哪个模型」
    # 能在一次查询里对上，不用再去 join 日志。
    #
    # ``credential_id`` 刻意不加外键：凭据会被删除（换账号、Key 泄露后轮换），
    # 而用量是历史事实，不能因为删了个账号就让历史统计悬挂或级联消失。
    provider_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    provider_slug: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    provider_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    credential_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    account_label: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # True 表示这行 token 数是按字符数估的（上游没回流 usage），统计口径要能
    # 区分开，否则「实际计费」和「估算值」混在一张图里谁也不信。
    #
    # server_default 用 ``text("0")`` 而不是字符串 "0"：后者会渲染成
    # ``DEFAULT '0'``，SQLite 存文本，ORM 的 Boolean 做 ``bool('0')`` 得到 True
    # —— 存量行会被全部误判成「已估算」。
    tokens_estimated: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )

    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, index=True)



class AgentToolConfigModel(Base):
    __tablename__ = "agent_tool_configs"
    __table_args__ = (UniqueConstraint("mode", "tool_name", name="uq_agent_tool_mode_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    mode: Mapped[str] = mapped_column(String(32), index=True)
    tool_name: Mapped[str] = mapped_column(String(64), index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    requires_approval: Mapped[bool] = mapped_column(Boolean, default=False)
    approval_sub_tools_json: Mapped[str] = mapped_column(Text, default="[]")
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class AgentProfileModel(AuditColumnsMixin, Base):
    __tablename__ = "agent_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120))
    slug: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    system_prompt: Mapped[str] = mapped_column(Text)
    response_mode: Mapped[str] = mapped_column(String(32), default="general", index=True)
    avatar: Mapped[str | None] = mapped_column(String(64), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    listed: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    is_builtin: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    # 内置智能体被管理员改过的时间戳。非空 = 尊重现有配置，启动种子不再回写
    # 默认 prompt / 工具开关；清空（一键还原）后会重新跟随内置默认值。
    customized_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True)
    # 智能体绑定的知识库白名单改用 agent_profile_knowledge_bases 关联表
    # （2026-12-05）。knowledge_base_ids_json 保留一版灰度：写入时双写，
    # 读取时优先关联表、为空再回退 JSON，供存量库平滑过渡。
    # 空 = 不限制（按使用者权限检索全部可见库）；非空 = 只检索这些库。
    max_steps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    # 所有者：NULL = 平台内置（管理员可改、不可删）；有值 = 该用户自建，仅本人与管理员可管理
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    # private = 仅自己可见可用；public = 可出现在商店供他人安装
    visibility: Mapped[str] = mapped_column(String(16), default="private", index=True)
    # ── 启用范围（授权 ACL）──
    #   all      = 全体用户可用（商店可见、对话可用）
    #   selected = 仅 audience_user_ids 指定的用户可用；其他人在商店看不到、
    #              即使拿到 profile_id 也会在对话入口被直接拦截
    #   none     = 暂不开放给任何人（自己与管理员除外）—— "先不让任何人使用"
    # 与 agent_profile_audiences 表配合：audience 表存 selected 模式下的名单。
    audience_mode: Mapped[str] = mapped_column(String(16), default="all", index=True)
    # ── 一键发布为独立应用（公开聊天页 / 嵌入 widget）──
    published: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    # 公开访问的短 ID（不可猜测），随发布生成；下线保留以便重新上线
    publish_slug: Mapped[str | None] = mapped_column(String(32), unique=True, nullable=True)
    # {"title": "", "welcome": "", "access_code": ""}（访问码为空 = 无需口令）
    publish_config_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class AgentProfileVersionModel(Base):
    """智能体配置版本历史：保存/发布时快照，支持回滚。"""

    __tablename__ = "agent_profile_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("agent_profiles.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    # 整份可回滚配置：system_prompt/response_mode/max_steps + 工具与技能清单
    config_json: Mapped[str] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)


class AgentRunTraceModel(Base):
    """一次 agent run 的步骤瀑布（LLMOps 追踪）。每 run 一行。"""

    __tablename__ = "agent_run_traces"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(128), index=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    agent_profile_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    mode: Mapped[str] = mapped_column(String(32), default="general")
    status: Mapped[str] = mapped_column(String(16), default="running", index=True)  # running/done/error
    # 时间序步骤：[{kind, name, ts_ms, duration_ms, detail}, ...]（detail 已截断）
    steps_json: Mapped[str] = mapped_column(Text, default="[]")
    text_chars: Mapped[int] = mapped_column(Integer, default=0)
    reasoning_chars: Mapped[int] = mapped_column(Integer, default=0)
    tool_calls: Mapped[int] = mapped_column(Integer, default=0)
    llm_calls: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)
    finished_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True)


class AgentMessageFeedbackModel(Base):
    """用户对单条 AI 回复的评价（点赞/点踩 + 备注），LLMOps 标注回流的入口。"""

    __tablename__ = "agent_message_feedbacks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(128), index=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    message_index: Mapped[int] = mapped_column(Integer, default=0)
    # 回复内容指纹（前 200 字符 sha1），用于在会话历史里定位这条消息
    message_fingerprint: Mapped[str | None] = mapped_column(String(64))
    rating: Mapped[str] = mapped_column(String(8))  # up / down
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)


class EvalDatasetModel(AuditColumnsMixin, Base):
    """智能体评测数据集：一组固定输入 + 期望，用于提示词回归。"""

    __tablename__ = "agent_eval_datasets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)


class EvalCaseModel(Base):
    __tablename__ = "agent_eval_cases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    dataset_id: Mapped[int] = mapped_column(ForeignKey("agent_eval_datasets.id", ondelete="CASCADE"), index=True)
    input: Mapped[str] = mapped_column(Text)
    # {"contains": ["关键词1"], "not_contains": []} —— MVP 评分规则
    expected_json: Mapped[str] = mapped_column(Text, default="{}")
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)


class EvalRunModel(Base):
    __tablename__ = "agent_eval_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    dataset_id: Mapped[int] = mapped_column(ForeignKey("agent_eval_datasets.id"), index=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("agent_profiles.id", ondelete="CASCADE"), index=True)
    profile_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="running", index=True)  # running/done/error
    total: Mapped[int] = mapped_column(Integer, default=0)
    passed: Mapped[int] = mapped_column(Integer, default=0)
    # [{case_id, input, output, passed, error, duration_ms, tool_calls}]
    results_json: Mapped[str] = mapped_column(Text, default="[]")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)
    finished_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True)


class AgentProfileToolModel(Base):
    __tablename__ = "agent_profile_tools"
    __table_args__ = (UniqueConstraint("profile_id", "tool_name", name="uq_agent_profile_tool"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("agent_profiles.id", ondelete="CASCADE"), index=True)
    tool_name: Mapped[str] = mapped_column(String(64), index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    requires_approval: Mapped[bool] = mapped_column(Boolean, default=False)
    approval_sub_tools_json: Mapped[str] = mapped_column(Text, default="[]")
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class SkillModel(AuditColumnsMixin, Base):
    __tablename__ = "skills"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120))
    slug: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    root_dir: Mapped[str] = mapped_column(String(767), unique=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)

    # 资产化扩展（schema 演进由 alembic 负责，见 backend/alembic/）
    version: Mapped[int] = mapped_column(default=1)
    trigger_patterns_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    validation_rules_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    usage_count: Mapped[int] = mapped_column(default=0)
    last_used_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True)
    visibility: Mapped[str] = mapped_column(String(16), default="private", index=True)  # private / team / restricted


class AgentProfileKnowledgeBaseModel(Base):
    """智能体 ↔ 知识库白名单（关联表，替代 ``agent_profiles.knowledge_base_ids_json``）。

    原实现存 JSON ``[1,2]``：没有外键、知识库删除后留下悬空 ID、
    也查不了「某个知识库被哪些智能体绑定」。
    """
    __tablename__ = "agent_profile_knowledge_bases"
    __table_args__ = (
        UniqueConstraint("profile_id", "knowledge_base_id", name="uq_agent_profile_kb"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[int] = mapped_column(
        ForeignKey("agent_profiles.id", ondelete="CASCADE"), index=True
    )
    knowledge_base_id: Mapped[int] = mapped_column(
        ForeignKey("knowledge_bases.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)


class AgentProfileSkillModel(Base):
    __tablename__ = "agent_profile_skills"
    __table_args__ = (UniqueConstraint("profile_id", "skill_id", name="uq_agent_profile_skill"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("agent_profiles.id", ondelete="CASCADE"), index=True)
    skill_id: Mapped[int] = mapped_column(ForeignKey("skills.id"), index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class UserInstalledAgentModel(Base):
    __tablename__ = "user_installed_agents"
    __table_args__ = (UniqueConstraint("user_id", "profile_id", name="uq_user_installed_agent"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("agent_profiles.id", ondelete="CASCADE"), index=True)
    pinned: Mapped[bool] = mapped_column(Boolean, default=False)
    installed_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)


class UserInstalledExtensionModel(Base):
    """User-level installation of a catalog Skill or MCP server for the desktop client."""

    __tablename__ = "user_installed_extensions"
    __table_args__ = (
        UniqueConstraint("user_id", "kind", "item_id", name="uq_user_installed_extension"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # skill | mcp
    item_id: Mapped[int] = mapped_column(Integer, nullable=False)
    installed_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)


class AgentProfileAudienceModel(Base):
    __tablename__ = "agent_profile_audiences"
    __table_args__ = (UniqueConstraint("profile_id", "user_id", name="uq_agent_profile_audience"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("agent_profiles.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)


class AgentMessageModel(Base):
    __tablename__ = "agent_messages"
    __table_args__ = (
        Index("ix_agent_messages_session_created", "session_id", "created_at"),
        # M6-A3：会话历史按 id 升序分页（offset/limit），(session_id, id) 可直接走索引
        Index("ix_agent_messages_session_ord", "session_id", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(128), index=True)
    # ── 结构化列（阶段一）：消息本体可查询、可分页、可统计 ──
    # message_id 是 BaseMessage.id（稳定 UUID）。此列是普通索引（非唯一）：
    # 重复写入由应用层 session_storage.message_signature 去重（tool 结果按
    # tool_call_id 锚定，其余按 role+工具调用 id+正文哈希），不是靠 DB 唯一
    # 约束。刻意不加唯一索引 —— 存量库可能有重复 message_id，且 NULL 语义
    # 跨方言不一致，加唯一约束的迁移风险 > 收益。
    message_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    role: Mapped[str | None] = mapped_column(String(16), nullable=True, index=True)
    content_text: Mapped[str | None] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=True)
    content_parts_json: Mapped[str | None] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=True)
    tool_calls_json: Mapped[str | None] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=True)
    tool_call_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    reasoning_text: Mapped[str | None] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=True)
    metadata_json: Mapped[str | None] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=True)
    status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # 兼容灰度：message_json 保留一段时间，读路径在结构化列缺失时回退
    message_json: Mapped[str | None] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, index=True)


class ApprovalModel(Base):
    __tablename__ = "agent_approvals"
    __table_args__ = (Index("ix_agent_approvals_session_status", "session_id", "status"),)

    approval_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(128), index=True)
    tool_call_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    tool_name: Mapped[str] = mapped_column(String(128))
    arguments_json: Mapped[str] = mapped_column(Text, default="{}")
    status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)
    decided_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True)


class PptArtifactModel(Base):
    __tablename__ = "ppt_artifacts"

    artifact_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(128), index=True)
    title: Mapped[str] = mapped_column(String(256))
    slide_count: Mapped[int] = mapped_column(Integer, default=0)
    deck_json: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT, "mysql"))
    preview_html: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT, "mysql"))
    metadata_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)


class MCPServerModel(AuditColumnsMixin, Base):
    """MCP 服务器配置（管理员维护，供 Agent 发现并调用外部工具）"""

    __tablename__ = "mcp_servers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    # stdio | http | sse
    transport: Mapped[str] = mapped_column(String(16), default="http", index=True)
    url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    command: Mapped[str | None] = mapped_column(String(256), nullable=True)
    args_json: Mapped[str] = mapped_column(Text, default="[]")
    env_json: Mapped[str] = mapped_column(Text, default="{}")
    headers_json: Mapped[str] = mapped_column(Text, default="{}")
    timeout: Mapped[float] = mapped_column(default=60.0)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    # ── 内网接入选项（爬虫类 MCP 服务常用）────────────────────────────
    # 内网服务多为自签证书；官方 SDK 的 create_mcp_http_client 不暴露
    # verify 参数，只能在平台侧自建 httpx 客户端时传入。
    verify_tls: Mapped[bool] = mapped_column(Boolean, default=True)
    # 出网网段白名单（逗号分隔 CIDR）。MCP 服务本身可能要去访问内网站点，
    # 这时 SSRF 风险在 MCP 服务侧，平台无法代管；本字段用于**平台连 MCP
    # 服务**这一跳的地址校验（空 = 不限制，仅对管理员配置的地址生效）。
    allowed_cidrs: Mapped[str] = mapped_column(Text, default="")
    # 该 MCP 服务是否允许被普通（非管理员）智能体使用。
    # 内网爬虫类服务默认 false —— 必须在 profile 上显式授权。
    user_accessible: Mapped[bool] = mapped_column(Boolean, default=True)
    # 凭据来源：指向一个已配置的「集成」，用户在该集成下配置的凭据
    # 会在调用本 MCP 工具时按 $CREDENTIAL.<字段> 注入（值不进模型上下文）。
    # 为空表示本服务不接收凭据注入。
    external_system_id: Mapped[int | None] = mapped_column(
        ForeignKey("external_systems.id"), nullable=True, index=True
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_connected_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class AgentProfileMCPServerModel(Base):
    """智能体 profile ↔ MCP 服务器授权。

    MCP 工具此前是**全局注册**到所有 Agent 的（factory.py 里无条件
    register），没有 profile 级授权 —— 这跟外部系统（agent_profile_external_systems）
    的模型不一致。内网爬虫这类 MCP 服务必须限定在指定智能体上。
    """

    __tablename__ = "agent_profile_mcp_servers"
    __table_args__ = (UniqueConstraint("profile_id", "server_name", name="uq_profile_mcp_server"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("agent_profiles.id", ondelete="CASCADE"), index=True)
    server_name: Mapped[str] = mapped_column(String(120), index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class VideoArtifactModel(Base):
    __tablename__ = "video_artifacts"

    artifact_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(128), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[str] = mapped_column(String(64), index=True)
    title: Mapped[str] = mapped_column(String(256))
    video_path: Mapped[str] = mapped_column(Text)
    thumbnail_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_sec: Mapped[float] = mapped_column(Float, default=0)
    resolution: Mapped[str] = mapped_column(String(32), default="1920x1080")
    fps: Mapped[int] = mapped_column(Integer, default=30)
    template_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    has_soundtrack: Mapped[bool] = mapped_column(Boolean, default=False)
    file_size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    metadata_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)


class AnnouncementModel(AuditColumnsMixin, Base):
    __tablename__ = "announcements"
    __table_args__ = (
        Index("ix_announcements_publish_window", "is_published", "starts_at", "ends_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    eyebrow: Mapped[str] = mapped_column(String(80), default="系统公告")
    title: Mapped[str] = mapped_column(String(160))
    subtitle: Mapped[str] = mapped_column(Text, default="")
    body: Mapped[str] = mapped_column(Text, default="")
    image_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_format: Mapped[str] = mapped_column(String(16), default="markdown")
    theme: Mapped[str] = mapped_column(String(32), default="aurora", index=True)
    cta_label: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cta_link: Mapped[str | None] = mapped_column(String(512), nullable=True)
    is_published: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    dismissible: Mapped[bool] = mapped_column(Boolean, default=True)
    show_once: Mapped[bool] = mapped_column(Boolean, default=True)
    starts_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True, index=True)
    ends_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True, index=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class ApiKeyModel(AuditColumnsMixin, Base):
    """供外部软件调用 OpenAI 兼容网关（/v1/*）的 API Key（sk-agenticos-*）。"""

    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(128), default="default")
    prefix: Mapped[str] = mapped_column(String(32), index=True)
    key_hash: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_used_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class WebsiteDeployModel(Base):
    __tablename__ = "website_deploys"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(128), index=True)
    project_slug: Mapped[str] = mapped_column(String(128), index=True)
    stack: Mapped[str] = mapped_column(String(16))
    dist_path: Mapped[str] = mapped_column(String(512))
    target_domain: Mapped[str | None] = mapped_column(String(255), nullable=True)
    deploy_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    # 作品库可见性：public = 审批后发布到 /sites/ 对外可见；
    # private = 仅部署者（和管理员）在作品库可见，访问走带签名的私有端点
    visibility: Mapped[str] = mapped_column(String(16), default="private")
    # 私密站点的访问令牌（部署完成时签发的 30 天 JWT，作品库可重置）
    access_token: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # 展示名：部署时用户可填；留空则回退会话标题 / project_slug（见 _serialize）
    title: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # 短链码：对外地址 /s/<code>（8 位）。不暴露 uid/session/版本，
    # 分享时不必带一长串目录名。唯一性由服务层保证（碰撞时重试）。
    short_code: Mapped[str | None] = mapped_column(String(16), nullable=True, index=True)
    # 网站说明：部署时用户填写，审批页展示给管理员判断用途
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 封面截图：部署完成后 Playwright 异步截取首屏并压缩，存 data/ 下的相对路径
    cover_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # 访问统计：凡经过本平台站点端点的请求都计数（含作品库外链 / 私密签名访问）
    view_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_viewed_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True)
    requested_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    approved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class PublishedItemModel(Base):
    """作品库里的非网站类作品（PPT / 文档 / 表格）。

    与 website_deploys 分表而不是合表：网站的发布链路建立在"静态目录 +
    nginx alias + 首屏截图"之上，与文件型产物的"二进制下载 + 类型化预览"
    语义完全不同，硬塞进一张表会让两套都变别扭。
    """

    __tablename__ = "published_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # ppt / document / sheet
    kind: Mapped[str] = mapped_column(String(16), index=True)
    session_id: Mapped[str] = mapped_column(String(128), index=True)
    # 指向源产物：ppt = artifact_id；document/sheet = 工作区目录名
    source_ref: Mapped[str] = mapped_column(String(160), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    # 文件型产物只能公开（用户明确要求）
    visibility: Mapped[str] = mapped_column(String(16), default="public", index=True)
    # pending / approved / deployed / rejected / cancelled / superseded / failed
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    # 对外短链 /s/{short_code}
    short_code: Mapped[str] = mapped_column(String(16), unique=True, index=True)
    # 发布后的文件目录（相对 ARTIFACT_PUBLISH_DIR）
    file_path: Mapped[str] = mapped_column(String(300), default="")
    # 封面图（PPT 首页 / 文档表格用类型图标，不生成封面时为空）
    cover_path: Mapped[str | None] = mapped_column(String(300), nullable=True)
    view_count: Mapped[int] = mapped_column(Integer, default=0)
    last_viewed_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True)
    requested_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    approved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class WebsiteViewModel(Base):
    """网站访问明细。

    只记「谁在什么时候从哪里点进来」，**不存 IP**（隐私与体积）。
    ``source`` 用来区分访问入口：direct / gallery / embed / api。
    聚合值（总数 / 最近访问）冗余在 ``website_deploys`` 上，避免每次列表
    都扫明细表。
    """

    __tablename__ = "website_views"
    __table_args__ = (Index("ix_website_views_deploy_created", "deploy_id", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    deploy_id: Mapped[int | None] = mapped_column(ForeignKey("website_deploys.id"), nullable=True)
    project_slug: Mapped[str] = mapped_column(String(128), index=True)
    # direct=直接打开 / gallery=作品库 / embed=嵌入 / api=接口调用
    source: Mapped[str] = mapped_column(String(32), default="direct", server_default="direct")
    referer_host: Mapped[str | None] = mapped_column(String(255), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, index=True)


class MemoryModel(AuditColumnsMixin, Base):
    """L1: Atom 事实层（向后兼容旧表）"""
    __tablename__ = "memories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    content: Mapped[str] = mapped_column(Text)
    memory_type: Mapped[str] = mapped_column(String(32), default="fact")
    importance: Mapped[float] = mapped_column(default=0.5)
    tags_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str] = mapped_column(String(32), default="auto")  # auto / manual / tool
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)

    # 分层蒸馏扩展字段（schema 演进由 alembic 负责，见 backend/alembic/）
    layer: Mapped[str] = mapped_column(String(8), default="L1", index=True)
    scenario_id: Mapped[int | None] = mapped_column(ForeignKey("memory_scenarios.id"), nullable=True, index=True)
    embedding_model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    embedding_updated_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True)
    last_accessed_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True, index=True)
    access_count: Mapped[int] = mapped_column(default=0)
    visibility: Mapped[str] = mapped_column(String(16), default="private", index=True)  # private / team / restricted

    # 知识库扩展字段
    scope: Mapped[str] = mapped_column(String(10), default="user", index=True)  # user / org
    knowledge_base_id: Mapped[int | None] = mapped_column(ForeignKey("knowledge_bases.id", ondelete="SET NULL"), nullable=True, index=True)
    authority_level: Mapped[str] = mapped_column(String(10), default="L1", index=True)  # L3 / L2 / L1 / L0


class MemoryConversationModel(Base):
    """L0: 原始对话完整留存（用于回溯、审计、重新蒸馏）"""
    __tablename__ = "memory_conversations"
    __table_args__ = (
        Index("ix_mem_conv_user_created", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    session_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    user_message: Mapped[str] = mapped_column(Text)
    assistant_message: Mapped[str] = mapped_column(Text)
    tokens_used: Mapped[int] = mapped_column(default=0)
    metadata_json: Mapped[str] = mapped_column(Text, default="{}")  # 模式、工具调用摘要
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, index=True)


class MemoryScenarioModel(Base):
    """L2: 场景块（围绕项目/主题聚合）"""
    __tablename__ = "memory_scenarios"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(128))
    summary: Mapped[str] = mapped_column(Text)
    tags_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # atom_ids_json 已删除（2026-12-05）：它是 memories.scenario_id 外键的
    # 冗余副本 —— 成员关系早已通过 MemoryModel.scenario_id 表达（一对多），
    # 存一份 JSON 列表只会漂移。查成员直接 `WHERE scenario_id = ?`。
    # conversation_ids_json 已删除（2026-12-05）：全仓只写不读的死字段。
    embedding_model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_accessed_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, index=True)
    access_count: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class MemoryPersonaModel(Base):
    """L3: 用户长期画像（跨场景稳定模式）"""
    __tablename__ = "memory_personas"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True, index=True)
    identity_json: Mapped[str] = mapped_column(Text, default="{}")
    preferences_json: Mapped[str] = mapped_column(Text, default="{}")
    tech_stack_json: Mapped[str] = mapped_column(Text, default="[]")
    goals_json: Mapped[str] = mapped_column(Text, default="[]")
    projects_json: Mapped[str] = mapped_column(Text, default="[]")
    version: Mapped[int] = mapped_column(default=1)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


# ---------------------------------------------------------------------------
# External system integration
# ---------------------------------------------------------------------------


class ExternalSystemModel(AuditColumnsMixin, Base):
    __tablename__ = "external_systems"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(Text, default="")
    category: Mapped[str] = mapped_column(String(32), default="other", index=True)  # 预设分类，见 INTEGRATION_CATEGORIES
    base_url: Mapped[str] = mapped_column(String(512))
    auth_type: Mapped[str] = mapped_column(String(32))  # api_key / bearer / basic / oauth2 / custom
    credential_template_json: Mapped[str] = mapped_column(Text, default="{}")  # user credential field definitions
    oauth_client_id_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    oauth_client_secret_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    oauth_auth_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    oauth_token_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    oauth_scope: Mapped[str | None] = mapped_column(String(512), nullable=True)
    oauth_refresh_token_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    jwt_login_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    jwt_refresh_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    jwt_refresh_body_template: Mapped[str | None] = mapped_column(Text, nullable=True)  # e.g. {"grant_type":"refresh_token","refresh_token":"{refresh_token}"}
    jwt_refresh_token_path: Mapped[str | None] = mapped_column(String(256), nullable=True)  # e.g. data.refresh_token
    advanced_auth_json: Mapped[str] = mapped_column(Text, default="{}")  # sign/encrypt/decrypt config
    jwt_request_body_template: Mapped[str | None] = mapped_column(Text, nullable=True)  # e.g. {"username":"{username}","password":"{password}"}
    jwt_response_token_path: Mapped[str | None] = mapped_column(String(256), nullable=True)  # e.g. data.access_token
    jwt_response_expires_path: Mapped[str | None] = mapped_column(String(256), nullable=True)  # e.g. data.expires_in
    jwt_response_token_header: Mapped[str | None] = mapped_column(String(128), nullable=True)  # e.g. dinky-token (Sa-Token style)
    login_token_source: Mapped[str | None] = mapped_column(String(16), nullable=True)  # header / body (default: body)
    login_inject_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)  # bearer / header (default: bearer)
    login_inject_header_name: Mapped[str | None] = mapped_column(String(128), nullable=True)  # e.g. dinky-token, Cookie, X-Auth-Token
    headers_json: Mapped[str] = mapped_column(Text, default="{}")  # extra fixed headers
    published: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    # 可见性：public = 所有用户可见；private = 仅有后台集成权限者可见。
    # 两者都必须绑定到智能体才会在用户侧集成市场出现。
    visibility: Mapped[str] = mapped_column(String(16), default="public", index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    default_credential_data_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True, comment="管理员默认凭据(加密JSON)")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class ExternalUserCredentialModel(Base):
    __tablename__ = "external_user_credentials"
    __table_args__ = (UniqueConstraint("user_id", "system_id", name="uq_user_ext_credential"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    system_id: Mapped[int] = mapped_column(ForeignKey("external_systems.id"), index=True)
    credential_data_encrypted: Mapped[str] = mapped_column(Text, default="")
    oauth_access_token_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    oauth_refresh_token_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    oauth_expires_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True)
    cached_jwt_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    jwt_expires_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True)
    connection_status: Mapped[str] = mapped_column(String(32), default="connected", index=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class ExternalApiModel(Base):
    __tablename__ = "external_apis"
    __table_args__ = (UniqueConstraint("system_id", "name", name="uq_external_api_system_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    system_id: Mapped[int] = mapped_column(ForeignKey("external_systems.id"), index=True)
    name: Mapped[str] = mapped_column(String(128))  # tool function name, e.g. jira_create_issue
    display_name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(Text, default="")
    method: Mapped[str] = mapped_column(String(8))  # GET / POST / PUT / DELETE / PATCH
    path: Mapped[str] = mapped_column(String(512))  # relative path, e.g. /rest/api/2/issue
    request_body_schema: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON Schema
    response_example: Mapped[str | None] = mapped_column(Text, nullable=True)
    requires_approval: Mapped[bool] = mapped_column(Boolean, default=False)
    timeout_seconds: Mapped[int] = mapped_column(Integer, default=30)
    body_wrapper_key: Mapped[str | None] = mapped_column(String(64), nullable=True)  # 如 "params"，body 包为 {"params":{...}}
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class ExternalApiParamModel(Base):
    __tablename__ = "external_api_params"
    __table_args__ = (UniqueConstraint("api_id", "name", name="uq_external_param_api_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    api_id: Mapped[int] = mapped_column(ForeignKey("external_apis.id"), index=True)
    name: Mapped[str] = mapped_column(String(64))
    param_type: Mapped[str] = mapped_column(String(16))  # path / query / body
    data_type: Mapped[str] = mapped_column(String(16), default="string")  # string / integer / boolean / object
    required: Mapped[bool] = mapped_column(Boolean, default=False)
    description: Mapped[str] = mapped_column(Text, default="")
    default_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 参数来源：static(固定值) / user_input(用户输入) / user_credential(用户凭据)
    param_source: Mapped[str] = mapped_column(String(16), default="static")
    # 用户输入/凭据时的显示标签
    label: Mapped[str | None] = mapped_column(String(64), nullable=True)


class AgentProfileExternalSystemModel(Base):
    __tablename__ = "agent_profile_external_systems"
    __table_args__ = (UniqueConstraint("profile_id", "system_id", name="uq_profile_ext_system"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("agent_profiles.id", ondelete="CASCADE"), index=True)
    system_id: Mapped[int] = mapped_column(ForeignKey("external_systems.id"), index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class SystemSettingModel(Base):
    __tablename__ = "system_settings"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[str] = mapped_column(String(1024), default="")
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


# ---------------------------------------------------------------------------
# Knowledge Base System
# ---------------------------------------------------------------------------


class KnowledgeBaseModel(AuditColumnsMixin, Base):
    """知识库定义"""
    __tablename__ = "knowledge_bases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    purpose: Mapped[str] = mapped_column(Text, default="")  # 目标声明：定义知识库关注什么、不关注什么
    # 团队（team）作用域已整体下线：组织模型删除后 team 共享从未落地。
    # scope 是内部兼容字段（org=具备共享能力 / personal=个人专属），产品上
    # 不再有「组织」概念。用户侧创建时显式传 visibility="private" 即为
    # 「我的知识库」，要分享时改 public/restricted，无需理解 scope。
    scope: Mapped[str] = mapped_column(String(20), default="org", index=True)  # org / personal
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    visibility: Mapped[str] = mapped_column(String(20), default="public")  # public / restricted / private
    settings_json: Mapped[str] = mapped_column(Text, default="{}")  # 编译参数（LLM 模型、chunk 大小等）
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class KBDocumentModel(Base):
    """原始文档"""
    __tablename__ = "kb_documents"
    __table_args__ = (
        Index("ix_kb_documents_kb_status", "knowledge_base_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    knowledge_base_id: Mapped[int] = mapped_column(ForeignKey("knowledge_bases.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(500))
    file_path: Mapped[str] = mapped_column(String(1000))
    file_type: Mapped[str] = mapped_column(String(20))  # pdf / docx / md / html / epub
    file_size: Mapped[int] = mapped_column(Integer, default=0)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)  # SHA256，用于增量编译
    version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)  # pending / compiling / compiled / failed
    compiled_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    uploaded_by: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class KBWikiPageModel(Base):
    """Wiki 编译产物页面"""
    __tablename__ = "kb_wiki_pages"
    __table_args__ = (
        Index("ix_kb_wiki_pages_kb_type", "knowledge_base_id", "page_type"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    knowledge_base_id: Mapped[int] = mapped_column(ForeignKey("knowledge_bases.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(500))
    slug: Mapped[str] = mapped_column(String(500), index=True)
    page_type: Mapped[str] = mapped_column(String(30), index=True)  # entity / concept / source_summary / synthesis / comparison / faq / procedure
    content: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT, "mysql"))
    # 自动生成的一句话摘要：参与检索命中（标题不符但摘要命中也能召回本页），
    # 参考 Dify 的 Summary Auto-Gen；为空时检索只匹配正文
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    frontmatter_json: Mapped[str] = mapped_column(Text, default="{}")  # YAML frontmatter 结构化存储
    # sources_json 已删除（2026-12-05）：改用 kb_page_sources 关联表，
    # 读写走 services/knowledge/sources.py（对外仍是 "kb_document:3" 字符串契约）。
    embedding: Mapped[str | None] = mapped_column(Text, nullable=True)  # 向量 embedding
    authority_level: Mapped[str] = mapped_column(String(10), default="L1", index=True)  # L3 / L2 / L1 / L0
    conflicts_json: Mapped[str] = mapped_column(Text, default="[]")  # 冲突标记
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class KBPageSourceModel(Base):
    """Wiki 页面的溯源来源（关联表，替代 ``kb_wiki_pages.sources_json``）。

    原实现把来源存成 JSON 数组 ``["kb_document:3", "kb_document:7"]``：
    没有外键、无法 join、改一个来源要全量重写、也查不了「哪些页面引用了
    文档 3」。

    来源是**字符串引用**而非纯 ID —— 可能指向文档（``kb_document``）或
    页面（``kb_page``），所以拆成 ``source_type`` + ``source_id`` 两列。
    """
    __tablename__ = "kb_page_sources"
    __table_args__ = (
        UniqueConstraint("page_id", "source_type", "source_id", name="uq_kb_page_source"),
        Index("ix_kb_page_sources_doc", "source_type", "source_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    page_id: Mapped[int] = mapped_column(
        ForeignKey("kb_wiki_pages.id", ondelete="CASCADE"), index=True
    )
    # kb_document / kb_page（与旧 JSON 里的 "kb_document:3" 前缀一致）
    source_type: Mapped[str] = mapped_column(String(32), default="kb_document")
    source_id: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)

    def as_ref(self) -> str:
        """还原成旧格式的引用串（API 对外契约保持不变）。"""
        return f"{self.source_type}:{self.source_id}"


class KBWikiLinkModel(Base):
    """页面间链接关系，用于知识图谱"""
    __tablename__ = "kb_wiki_links"
    __table_args__ = (
        Index("ix_kb_wiki_links_source", "source_page_id"),
        Index("ix_kb_wiki_links_target", "target_page_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_page_id: Mapped[int] = mapped_column(ForeignKey("kb_wiki_pages.id", ondelete="CASCADE"), index=True)
    target_page_id: Mapped[int] = mapped_column(ForeignKey("kb_wiki_pages.id", ondelete="CASCADE"), index=True)
    link_type: Mapped[str] = mapped_column(String(20), default="reference")  # reference / related / contradicts / extends
    context: Mapped[str | None] = mapped_column(String(500), nullable=True)  # 链接上下文


class KBChunkModel(Base):
    """Wiki 页面的段级切片。

    为什么需要独立一张表：页级 embedding 把整页压成一个向量，长页（编译出的
    source_summary / synthesis 动辄数千字）的主题会被「平均」掉，问其中某一节
    往往召不回本页。段级切片的收益有两块——

    1. 向量召回按段算，长尾内容不再被平均；
    2. 命中片段直接取「真正命中的那一段」，不再靠启发式猜哪段相关。

    页级 ``kb_wiki_pages.embedding`` 保留：段表为空（存量库、切块失败）时
    检索自动退化为页级向量，不会因为新表没数据就丢掉整个语义通道。
    """

    __tablename__ = "kb_chunks"
    __table_args__ = (
        Index("ix_kb_chunks_page_chunk", "page_id", "chunk_index"),
        Index("ix_kb_chunks_kb", "knowledge_base_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    page_id: Mapped[int] = mapped_column(ForeignKey("kb_wiki_pages.id", ondelete="CASCADE"), index=True)
    knowledge_base_id: Mapped[int] = mapped_column(ForeignKey("knowledge_bases.id", ondelete="CASCADE"), index=True)
    chunk_index: Mapped[int] = mapped_column(Integer, default=0)
    # 该段所属的最近一级 Markdown 标题，向量化时前置（Contextual Retrieval 的简化版）
    heading: Mapped[str | None] = mapped_column(String(500), nullable=True)
    content: Mapped[str] = mapped_column(Text)
    char_start: Mapped[int] = mapped_column(Integer, default=0)
    char_end: Mapped[int] = mapped_column(Integer, default=0)
    embedding: Mapped[str | None] = mapped_column(Text, nullable=True)  # base64(float32)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)


class KBIngestTaskModel(Base):
    """文档编译任务"""
    __tablename__ = "kb_ingest_tasks"
    __table_args__ = (
        # 注意：不能叫 ix_kb_ingest_tasks_status，会与 status 列 index=True 的自动索引重名
        Index("ix_kb_ingest_tasks_kb_status", "knowledge_base_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    knowledge_base_id: Mapped[int] = mapped_column(ForeignKey("knowledge_bases.id", ondelete="CASCADE"), index=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("kb_documents.id"), index=True)
    task_type: Mapped[str] = mapped_column(String(20), default="compile")  # compile / recompile / delete
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)  # pending / running / completed / failed / retrying
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    max_retries: Mapped[int] = mapped_column(Integer, default=3)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)


class KBReviewItemModel(Base):
    """人工审核项"""
    __tablename__ = "kb_review_items"
    __table_args__ = (
        Index("ix_kb_review_items_kb_status", "knowledge_base_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    knowledge_base_id: Mapped[int] = mapped_column(ForeignKey("knowledge_bases.id", ondelete="CASCADE"), index=True)
    review_type: Mapped[str] = mapped_column(String(30), index=True)  # conflict_resolution / page_creation / page_merge / page_delete / authority_upgrade
    title: Mapped[str] = mapped_column(String(500))
    description: Mapped[str] = mapped_column(Text, default="")
    options_json: Mapped[str] = mapped_column(Text, default="[]")  # 可选操作列表
    # related_page_ids_json / related_document_ids_json 已删除（2026-12-05）：
    # 改用 kb_review_item_links 关联表 —— 原实现要靠 Python 解析 JSON 才能
    # 判断「这个页对是否已被标记」（conflict_scanner._existing_pairs 每次
    # 把整批 JSON 拉进内存），改成关联表后可直接 SQL 查询。
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)  # pending / approved / rejected / resolved
    resolved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True)
    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)


class KBReviewItemLinkModel(Base):
    """审核项关联的资源（关联表，替代 ``kb_review_items.related_*_ids_json``）。

    一个审核项可关联多个 Wiki 页面 / 原始文档，用 ``link_type`` 区分。
    """
    __tablename__ = "kb_review_item_links"
    __table_args__ = (
        UniqueConstraint("review_item_id", "link_type", "target_id", name="uq_kb_review_item_link"),
        Index("ix_kb_review_item_links_target", "link_type", "target_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    review_item_id: Mapped[int] = mapped_column(
        ForeignKey("kb_review_items.id", ondelete="CASCADE"), index=True
    )
    # page / document
    link_type: Mapped[str] = mapped_column(String(16), default="page")
    target_id: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)


class KBAccessControlModel(Base):
    """知识库访问控制"""
    __tablename__ = "kb_access_control"
    __table_args__ = (
        UniqueConstraint("knowledge_base_id", "principal_type", "principal_id", name="uq_kb_access"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    knowledge_base_id: Mapped[int] = mapped_column(ForeignKey("knowledge_bases.id", ondelete="CASCADE"), index=True)
    # team 主体已下线：principal_type 实际只有 'user'（保留字段是为了兼容
    # 唯一约束与历史数据，不再支持 team 授权）。
    principal_type: Mapped[str] = mapped_column(String(10))  # user
    principal_id: Mapped[int] = mapped_column(Integer, index=True)  # user_id
    role: Mapped[str] = mapped_column(String(20), default="viewer")  # admin / editor / viewer
    granted_by: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)


# ---------------------------------------------------------------------------
# 企业权限体系（M6-C / docs/design/m6-design.md 第四节）
# ---------------------------------------------------------------------------


class RoleModel(Base):
    """自定义角色（Casbin ``p``/``g`` 的 sub 命名空间，兼具可读元数据）。"""

    __tablename__ = "roles"
    __table_args__ = (UniqueConstraint("slug", name="uq_roles_slug"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120))
    slug: Mapped[str] = mapped_column(String(64), index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    # 内置角色不允许删除，避免内置策略失去主体
    is_builtin: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    # 该角色启用的权限点 key 列表（JSON 数组）。null = 用 permission_catalog
    # 里内置角色的默认展开（兼容存量）；非 null = 管理员在矩阵 UI 自定义。
    permissions_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class CasbinRuleModel(Base):
    """Casbin 策略存储（对应 casbin 官方 adapter 的 ``casbin_rule`` 表）。

    列名 v0..v5 是 casbin 官方 adapter 的约定，adapter 实现见
    ``app/services/permission_service.py::SQLAlchemyAdapter``。
    """

    __tablename__ = "casbin_rule"
    __table_args__ = (
        Index("ix_casbin_rule_ptype_v0_v1", "ptype", "v0", "v1"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ptype: Mapped[str] = mapped_column(String(16), index=True)
    v0: Mapped[str | None] = mapped_column(String(256), nullable=True)
    v1: Mapped[str | None] = mapped_column(String(256), nullable=True)
    v2: Mapped[str | None] = mapped_column(String(256), nullable=True)
    v3: Mapped[str | None] = mapped_column(String(256), nullable=True)
    v4: Mapped[str | None] = mapped_column(String(256), nullable=True)
    v5: Mapped[str | None] = mapped_column(String(256), nullable=True)


# ---------------------------------------------------------------------------
# AI 提供商（LLM 后端）
# ---------------------------------------------------------------------------


class LlmProviderModel(Base):
    """AI 提供商：一套「怎么连大模型」的完整描述。

    ``provider_type`` 决定的是**认证方式**，不是厂商：

    - ``openai_compatible``：标准 OpenAI 兼容端点，Bearer API Key 认证。
      OpenAI / DeepSeek / 通义 / Ollama / vLLM 都归这一类，换厂商只改配置。
    - ``enterprise_cookie``：企业内网 AI 网关，登录态靠浏览器 Cookie，
      没有可用的 API Key。凭据与登录态见 ``LlmProviderCredentialModel``。

    ``is_default`` 全局唯一由服务层保证 —— SQLite 与 MySQL 都没有可移植的
    部分唯一索引（partial index），放在 DB 层会写出只在一种方言下成立的约束。
    """

    __tablename__ = "llm_providers"
    __table_args__ = (UniqueConstraint("slug", name="uq_llm_provider_slug"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120))
    slug: Mapped[str] = mapped_column(String(64), index=True)
    provider_type: Mapped[str] = mapped_column(String(32), default="openai_compatible", index=True)
    base_url: Mapped[str] = mapped_column(String(512), default="")
    model: Mapped[str] = mapped_column(String(128), default="")
    api_key_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    timeout_seconds: Mapped[int] = mapped_column(Integer, default=300)
    max_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    extra_json: Mapped[str] = mapped_column(Text, default="{}")
    description: Mapped[str] = mapped_column(Text, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class LlmProviderCredentialModel(Base):
    """企业类型提供商的登录态，**一个提供商下可以有多条账号**。

    单账号是旧实现的默认形态，但真实企业网关普遍按账号限配额：全部流量压在
    一个号上，一旦该号被限流或被安全策略锁定，整站对话同时不可用。因此这里
    改成账号池 —— 每个 provider 下挂多条凭据，构建网关时按
    ``priority`` + ``last_used_at`` 选号（见 ``credentials.acquire``）。

    **两种共存形态**：``user_id`` 为空的是系统级共享账号（与会话发起人
    无关）；非空的是「LDAP 账号 == 企业网关账号」部署下绑定到具体用户的
    凭据 —— 取号时优先用本人绑定行，保证上游看到的身份就是本人。

    刻意**不加** ``(provider_id, username)`` 唯一约束：账号未填用户名时是空串，
    唯一约束会让「先建凭据、后补用户名」的正常流程互相冲突。去重由服务层做。
    """

    __tablename__ = "llm_provider_credentials"
    __table_args__ = (Index("ix_llm_provider_cred_provider_status", "provider_id", "status"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    provider_id: Mapped[int] = mapped_column(ForeignKey("llm_providers.id", ondelete="CASCADE"), index=True)
    # 绑定的平台用户（LDAP 账号 == 企业网关账号的部署形态）。
    #
    # 为空 = 传统共享池账号，acquire 行为不变。
    # 非空 = 该凭据归这个用户所有：LDAP 登录时用其域账号密码自动登录
    # 百通拿 Cookie；取号优先用本人凭据（审计上上游看到的是本人身份）；
    # 自动重登失败（域密码已改）→ 吊销其平台会话强制重新登录。
    #
    # 不加 FK 约束：compat 层的 ALTER TABLE 加列在 SQLite 上带不了外键，
    # 引用完整性由服务层保证（写入前必查 users）。
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    # 展示名，例如「运营号-01」。留空时界面回退显示 username
    label: Mapped[str] = mapped_column(String(64), default="")
    username: Mapped[str] = mapped_column(String(255), default="")
    password_encrypted: Mapped[str] = mapped_column(Text, default="")
    cookie_encrypted: Mapped[str] = mapped_column(Text, default="")
    login_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # pending（从未登录）/ active / expired / failed
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    # 过期前自动重新登录；关闭后只能人工更新 Cookie
    auto_refresh: Mapped[bool] = mapped_column(Boolean, default=True)
    expire_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 轮换权重：小的优先。留出空档是为了「主力号 priority=10、备用号=90」
    priority: Mapped[int] = mapped_column(Integer, default=100, index=True)
    # 选号依据：最少使用优先，让配额在池内均匀摊开
    last_used_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True)
    # 连续失败计数：达到阈值后自动退出候选池，避免坏号被反复选中
    failure_count: Mapped[int] = mapped_column(Integer, default=0)
    # 人工停用（临时摘掉一个号但保留其凭据，便于恢复）
    disabled: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class LlmModelCatalogModel(Base):
    """某个提供商下可用模型的目录（从上游注册表或 ``/models`` 发现）。

    存在的理由：上游的「模型 ID」和「请求体里要填的模型名」经常不是同一个
    东西（上游常见 ``qwen3.6-35b`` vs ``Qwen3.6-35B-A3B``），而表单是一个自由
    文本框，填错只能等到调用时吃一个 404 ``Model Not Exist``。把目录落库后，
    界面能给出候选、能校验、也能按用途挑模型。

    ``provider.extra_json.roles`` 负责把用途（chat / reasoner / vision / image
    / title）映射到这里的 ``model_name``。
    """

    __tablename__ = "llm_provider_chat_models"
    __table_args__ = (
        UniqueConstraint("provider_id", "model_key", name="uq_llm_provider_model_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    provider_id: Mapped[int] = mapped_column(ForeignKey("llm_providers.id", ondelete="CASCADE"), index=True)
    # 上游注册表里的 ID（上游注册表 ID：qwen3.6-35b）
    model_key: Mapped[str] = mapped_column(String(128))
    # 请求体里真正要填的名字（请求体模型名：Qwen3.6-35B-A3B）
    model_name: Mapped[str] = mapped_column(String(128))
    # text-generation / image-text-to-text / text-to-image / any-to-any
    task_type: Mapped[str] = mapped_column(String(48), default="", index=True)
    max_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 采样参数等上游建议值，构建网关时并入 extra_body 之外的默认值
    extra_json: Mapped[str] = mapped_column(Text, default="{}")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class AuditLogModel(Base):
    """审计日志。

    ``action`` 用 ``resource.action`` 形式（如 ``knowledge.create``），
    ``result`` 取 allow / deny / error。两个复合索引分别服务
    「某人的操作时间线」与「某资源的变更时间线」两类查询。
    """

    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("ix_audit_logs_actor_created", "actor_id", "created_at"),
        Index("ix_audit_logs_resource_created", "resource_type", "resource_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    actor_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    action: Mapped[str] = mapped_column(String(64), index=True)
    resource_type: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    resource_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    result: Mapped[str] = mapped_column(String(16), default="allow", index=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # 已脱敏的 JSON 文本（密码/token 不落库，长值截断）
    detail_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, index=True)


class FeedbackIssueModel(Base):
    """一条公开反馈/建议/缺陷。默认全员可见，private 仅提交者+管理员。"""
    __tablename__ = "feedback_issues"
    __table_args__ = (
        Index("ix_feedback_issues_status_created", "status", "created_at"),
        Index("ix_feedback_issues_votes", "vote_count"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    # bug / feature / question / other
    type: Mapped[str] = mapped_column(String(20), default="feature", index=True)
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text, default="")
    # open / confirmed / in_progress / resolved / shipped / closed
    status: Mapped[str] = mapped_column(String(20), default="open", index=True)
    # low / medium / high（管理员设定）
    priority: Mapped[str] = mapped_column(String(10), default="medium")
    # public / private
    visibility: Mapped[str] = mapped_column(String(10), default="public", index=True)
    # 自动附带的脱敏上下文：{page, session_id, mode, model, trace_id, user_agent}
    context_json: Mapped[str] = mapped_column(Text, default="{}")
    # 反规范化计数，便于排序/列表，避免每次 JOIN 聚合
    vote_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    comment_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    resolved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True)
    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    shipped_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, index=True)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class FeedbackCommentModel(Base):
    """反馈下的讨论/官方回复/系统状态变更评论。"""
    __tablename__ = "feedback_comments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    issue_id: Mapped[int] = mapped_column(ForeignKey("feedback_issues.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    body: Mapped[str] = mapped_column(Text, default="")
    is_official: Mapped[bool] = mapped_column(Boolean, default=False)
    is_system: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)


class FeedbackVoteModel(Base):
    """「我也有这个问题 / +1」投票，一人一帖一票。"""
    __tablename__ = "feedback_votes"
    __table_args__ = (
        UniqueConstraint("issue_id", "user_id", name="uq_feedback_votes_issue_user"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    issue_id: Mapped[int] = mapped_column(ForeignKey("feedback_issues.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)


class OtelSpanModel(Base):
    """OpenTelemetry span 落库（战线 D：纯库埋点写自家 DB，3F.0）。

    DBSpanExporter 批量写入；展示沿用 traces/evals tab，不接外部系统。
    """

    __tablename__ = "otel_spans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trace_id: Mapped[str] = mapped_column(String(32), index=True)
    span_id: Mapped[str] = mapped_column(String(16), unique=True)
    parent_span_id: Mapped[str | None] = mapped_column(String(16), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(200), index=True)
    kind: Mapped[str] = mapped_column(String(16), default="internal")
    status: Mapped[str] = mapped_column(String(16), default="unset")
    attributes_json: Mapped[str] = mapped_column(Text, default="{}")
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, index=True)
    ended_at: Mapped[datetime | None] = mapped_column(AppDateTime(), nullable=True)


# ──────────────────────────────────────────────────────────────────────
# 网站应用化（docs/research/网站应用化设计.md 步骤 1 + 2）
# 应用 = 已发布网站 + 数据模型 + 权限声明；manifest 与审批见
# app/services/app_platform/manifest.py，端点见 api/v1/endpoints/app_platform.py
# ──────────────────────────────────────────────────────────────────────


class AppModel(Base):
    """一个应用：网站 + manifest 声明 + 应用级 secret。

    manifest 有「生效」与「待审批」两份：``manifest_json`` 是当前生效版本
    （deployed 后才有值），``pending_manifest_json`` 是管理员审批中的候选版本
    （批准后写入 manifest_json 并清空）——plan diff 就在这两份之间生成。
    """

    __tablename__ = "apps"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: str(uuid4()))
    name: Mapped[str] = mapped_column(String(120))
    slug: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    # 当前生效的 manifest（agenticos.app.json 全文）；NULL = 尚无生效版本（draft）
    manifest_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 待审批的 manifest 候选版本；approve 后成为生效版本，reject / 重新提交时被覆盖
    pending_manifest_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # draft / pending / deployed / rejected（与 website_deploys 状态机对齐，设计文档 5.3）
    status: Mapped[str] = mapped_column(String(16), default="draft", index=True)
    # 平台侧创建者（管理员）；应用级用户在 app_users，与平台账号完全分离
    owner_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    # 应用 secret key 只存 sha256（对齐 api_keys 的哈希纪律），明文仅在创建时返回一次
    api_key_hash: Mapped[str] = mapped_column(String(64), default="")
    # 访问控制：all = 所有登录的平台用户都能进；allowlist = 仅 app_access 名单
    access_mode: Mapped[str] = mapped_column(String(16), default="all", index=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)


class WorkspaceFileModel(Base):
    """会话工作区文件注册表：上传/工具写盘/产物导出统一登记。

    为什么需要：此前前端靠扫工作区目录 + 扩展名白名单猜"什么算产物"，
    uploads/ 的文件被当 outputs/ 读、隐藏文件/临时文件混进产物库。
    注册表让每个文件有明确身份（kind / mime / source），前端按表查询，
    不再靠路径猜测。文件实体仍在 data/workspaces/ 下，表里只存索引。
    """
    __tablename__ = "workspace_files"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    user_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    session_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    rel_path: Mapped[str] = mapped_column(String(512), nullable=False)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), default="file", index=True)
    # kind: upload（用户上传）/ output（工具或产物导出）/ text（模型写文件）
    mime: Mapped[str | None] = mapped_column(String(128), nullable=True)
    size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # source: upload / write_text_file / analyze_with_pandas / build_document …
    artifact_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)

    __table_args__ = (
        UniqueConstraint("session_id", "rel_path", name="uq_workspace_file_session_path"),
        Index("ix_workspace_files_user_session", "user_id", "session_id"),
    )


class AppUserModel(Base):
    """应用终端用户（应用内账号体系）。

    两种身份来源（``platform_user_id`` 区分）：
    - ``builtin``：应用自有账号（邮箱 + 密码，外部客户不注册平台账号）；
    - ``platform``：**AgenticOS 平台账号**登录（同一平台用户在同一应用内
      只有一条记录，platform_user_id 关联 users.id；应用内权限仍按
      membership 角色与 owner 归属判定，与平台角色解耦）。

    email 在同一应用内唯一，跨应用可重复（每个应用是独立租户）。
    """

    __tablename__ = "app_users"
    __table_args__ = (
        UniqueConstraint("app_id", "email", name="uq_app_users_app_email"),
        # 同一平台账号在一个应用内只映射一条应用账号（NULL 不参与唯一性）
        Index("ux_app_users_app_platform", "app_id", "platform_user_id", unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    app_id: Mapped[str] = mapped_column(ForeignKey("apps.id"), index=True)
    email: Mapped[str] = mapped_column(String(255), index=True)
    # 平台账号来源：users.id；NULL = 应用自有账号（builtin 注册）。
    # SET NULL：平台账号被删后，应用内的账号映射行要保留（应用自有账号
    # 与历史审计都依赖它），只是不再指向平台用户。
    platform_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True,
    )
    display_name: Mapped[str] = mapped_column(String(120), default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)


class AppAccessModel(Base):
    """应用访问白名单（apps.access_mode = allowlist 时生效）。

    平台账号访问控制：只有名单里的平台用户才能换取应用令牌并读写数据；
    移除立即生效（每次请求实时查，不依赖令牌过期）。
    """

    __tablename__ = "app_access"
    __table_args__ = (
        UniqueConstraint("app_id", "user_id", name="uq_app_access_app_user"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    app_id: Mapped[str] = mapped_column(ForeignKey("apps.id"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)


class AppMembershipModel(Base):
    """应用内角色归属。

    角色**实时查库**，绝不进 JWT claim（设计文档 3.1 / 6.3：Supabase 明确警告
    JWT 里的 membership claim 会过期，被移除的成员在令牌刷新前仍能越权）。
    """

    __tablename__ = "app_memberships"
    __table_args__ = (UniqueConstraint("app_id", "app_user_id", name="uq_app_memberships_app_user"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    app_id: Mapped[str] = mapped_column(ForeignKey("apps.id"), index=True)
    app_user_id: Mapped[int] = mapped_column(ForeignKey("app_users.id"), index=True)
    # 角色列表（如 ["viewer"]），语义由 manifest.auth.roles 声明
    roles: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)


class AppRecordModel(Base):
    """应用数据共享表（设计文档 6.1 隔离档 C）：一张表服务所有应用。

    隔离三要素：``app_id``（应用）+ ``env``（dev/prod 环境隔离）+ ``model``
    （业务模型名）；``owner_id`` 是行级归属（app_user id 字符串），API 层按
    manifest permissions 注入行级过滤。``data`` 用 SQLAlchemy JSON 列存业务
    字段（SQLite/PG 通吃），字段校验只在 API 层做（平台掌控唯一写入口）。

    PG 部署时应再叠加 RLS policy（``using app_id + owner_id`` 双保险，写侧
    ``with check`` 分离，见设计文档 6.3）—— 本步不迁移，留注释待 PG 上线补。
    ``app_id`` 刻意不加外键：与设计文档 6.1 建表 SQL 一致，应用删除时物理清理
    数据（不留孤儿），复合主键下 FK 级联反而碍事。
    """

    __tablename__ = "app_records"
    __table_args__ = (Index("ix_app_records_app_env_model", "app_id", "env", "model"),)

    app_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    env: Mapped[str] = mapped_column(String(8), primary_key=True)
    model: Mapped[str] = mapped_column(String(64), primary_key=True)
    record_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now)
    updated_at: Mapped[datetime] = mapped_column(AppDateTime(), default=app_now, onupdate=app_now)
