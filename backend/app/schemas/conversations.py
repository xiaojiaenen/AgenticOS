from __future__ import annotations

from datetime import datetime


from app.schemas.base import AppBaseModel


class ConversationListItem(AppBaseModel):
    session_id: str
    user_id: int | None = None
    user_name: str | None = None
    user_email: str | None = None
    agent_profile_name: str | None = None
    summary: str | None = None
    first_message: str | None = None
    last_message: str | None = None
    message_count: int
    model_names: list[str]
    total_tokens: int
    input_tokens: int
    output_tokens: int
    llm_calls: int
    tool_calls: int
    avg_latency_ms: int
    created_at: datetime | None = None
    updated_at: datetime | None = None
    #: 会话来源（"web" 网页对话 / "external_api" 对外 API Key 网关）。
    #: 后台表格用它打标志，前台会话列表则直接过滤掉 external_api。
    source: str = "web"


class ConversationListResponse(AppBaseModel):
    items: list[ConversationListItem]
    total: int


class ConversationToolCall(AppBaseModel):
    id: str | None = None
    name: str
    arguments: dict[str, object] | None = None


class ConversationToolResult(AppBaseModel):
    tool_call_id: str | None = None
    name: str | None = None
    status: str = "success"
    result: str = ""


class ConversationDetailMessage(AppBaseModel):
    id: int
    role: str | None = None
    text: str = ""
    reasoning_text: str | None = None
    #: 自动注入的消息（系统提示 / 记忆注入 / 技能注入）——前端折叠为胶囊
    is_injected: bool = False
    tool_calls: list[ConversationToolCall] = []
    tool_results: list[ConversationToolResult] = []
    created_at: datetime | None = None


class ConversationArtifact(AppBaseModel):
    """会话产物（输出文件）：图片 / 表格 / 文档 / PPT / 网站 / 其它。"""

    name: str
    kind: str
    size: int
    url: str


class ConversationDetailResponse(AppBaseModel):
    session_id: str
    user_id: int | None = None
    user_name: str | None = None
    user_email: str | None = None
    agent_profile_name: str | None = None
    summary: str | None = None
    message_count: int
    model_names: list[str]
    total_tokens: int
    input_tokens: int
    output_tokens: int
    llm_calls: int
    tool_calls: int
    avg_latency_ms: int
    created_at: datetime | None = None
    updated_at: datetime | None = None
    messages_offset: int = 0
    messages_limit: int = 20
    messages: list[ConversationDetailMessage]
    artifacts: list[ConversationArtifact] = []
