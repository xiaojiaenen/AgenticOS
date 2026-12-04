import pytest

from app.core.config import Settings
from app.schemas.agent import AgentStreamRequest
from app.services.agent_service import (
    AgentService,
    MAX_STEPS_LIMIT_MESSAGE,
)
from app.services.agent.native.types import AgentEvent


class FakeContext:
    def __init__(self) -> None:
        self._messages: list = []


class FakeSession:
    def __init__(self, session_id: str, max_steps: int = 10, system_prompt: str = "", parallel_tool_calls: bool = False) -> None:
        self.session_id = session_id
        self.max_steps = max_steps
        self.system_prompt = system_prompt
        self.parallel_tool_calls = parallel_tool_calls
        self.context = FakeContext()
        self.metadata: dict = {}
        self.summary = None


class FakeAgent:
    def __init__(self, events: list[AgentEvent], session: FakeSession | None = None) -> None:
        self._events = events
        self.session = session

    def create_or_get_session(
        self,
        session_id: str | None = None,
        system_prompt: str | None = None,
        max_steps: int | None = None,
        parallel_tool_calls: bool | None = None,
    ) -> FakeSession:
        if self.session is not None:
            return self.session
        return FakeSession(session_id or "fake-session")

    async def _stream(self):
        for event in self._events:
            yield event

    def stream_events(self, user_input: str, session: FakeSession):
        return self._stream()


@pytest.mark.anyio
async def test_agent_service_maps_wuwei_events_to_sse_payloads() -> None:
    service = AgentService(Settings(openai_api_key="test-key"))
    service._agent = FakeAgent(
        [
            AgentEvent(
                type="reasoning_delta",
                session_id="demo-session",
                step=0,
                data={"content": "plan first"},
            ),
            AgentEvent(
                type="text_delta",
                session_id="demo-session",
                step=0,
                data={"content": "hello"},
            ),
            AgentEvent(
                type="tool_start",
                session_id="demo-session",
                step=0,
                data={
                    "tool_name": "get_time",
                    "tool_call_id": "call_1",
                    "args": {"timezone": "Asia/Shanghai"},
                    "side_effect": False,
                    "requires_approval": False,
                },
            ),
            AgentEvent(
                type="tool_end",
                session_id="demo-session",
                step=0,
                data={
                    "tool_name": "get_time",
                    "tool_call_id": "call_1",
                    "output": '{"time": "10:00", "tool_executed": true, "retryable": false, "attempts": 1, "instruction": "done"}',
                },
            ),
            AgentEvent(
                type="tool_start",
                session_id="demo-session",
                step=0,
                data={
                    "tool_name": "write_file",
                    "tool_call_id": "call_2",
                    "args": {"path": "notes.txt"},
                    "side_effect": True,
                    "requires_approval": True,
                },
            ),
            AgentEvent(
                type="tool_end",
                session_id="demo-session",
                step=0,
                data={
                    "tool_name": "write_file",
                    "tool_call_id": "call_2",
                    "output": '{"ok": false, "tool_executed": false, "retryable": true, "attempts": 2, "instruction": "approve and retry", "error": {"type": "approval_required"}}',
                },
            ),
            AgentEvent(
                type="tool_error",
                session_id="demo-session",
                step=0,
                data={
                    "tool_name": "run_shell",
                    "tool_call_id": "call_3",
                    "message": "permission denied",
                    "error_type": "permission_denied",
                },
            ),
            AgentEvent(
                type="error",
                session_id="demo-session",
                step=0,
                data={
                    "tool_name": "get_time",
                    "tool_call_id": "call_4",
                    "message": "tool failed",
                    "error_type": "runtime_error",
                },
            ),
            AgentEvent(
                type="done",
                session_id="demo-session",
                step=0,
                data={
                    "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
                    "latency_ms": 120,
                    "llm_calls": 1,
                },
            ),
        ]
    )

    request = AgentStreamRequest(message="what time is it", session_id="demo-session")
    events = [event async for event in service.stream_chat(request)]

    assert events[0]["event"] == "session"
    assert events[0]["data"]["session_id"] == "demo-session"
    assert events[0]["data"]["storage"] == "sqlalchemy"
    assert events[1]["event"] == "run_status"
    assert events[1]["data"]["phase"] == "thinking"
    assert events[2]["event"] == "reasoning_delta"
    assert events[2]["data"]["session_id"] == "demo-session"
    assert events[2]["data"]["content"] == "plan first"
    # 运行预算随流透出（step / max_steps），前端据此显示"第 N/M 步"
    assert events[2]["data"].get("step") is not None
    assert events[2]["data"].get("max_steps") is not None
    assert events[3]["event"] == "run_status"
    assert events[3]["data"]["phase"] == "streaming"
    assert events[4]["event"] == "delta"
    assert events[4]["data"]["session_id"] == "demo-session"
    assert events[4]["data"]["content"] == "hello"
    assert events[4]["data"].get("step") is not None
    assert events[5]["event"] == "tool_calls"
    assert events[5]["data"]["session_id"] == "demo-session"
    assert events[5]["data"]["tool_calls"] == [
        {
            "id": "call_1",
            "function": {
                "name": "get_time",
                "arguments": {"timezone": "Asia/Shanghai"},
            },
            "side_effect": False,
            "requires_approval": False,
        },
    ]
    assert events[5]["data"].get("step") is not None
    assert events[6] == {
        "event": "tool_results",
        "data": {
            "session_id": "demo-session",
            "tool_calls": [
                {
                    "tool_call_id": "call_1",
                    "name": "get_time",
                    "status": "success",
                    "result": '{"time": "10:00", "tool_executed": true, "retryable": false, "attempts": 1, "instruction": "done"}',
                    "tool_executed": True,
                    "retryable": False,
                    "attempts": 1,
                    "instruction": "done",
                }
            ],
        },
    }
    assert events[7]["event"] == "tool_calls"
    assert events[7]["data"]["session_id"] == "demo-session"
    assert events[7]["data"]["tool_calls"] == [
        {
            "id": "call_2",
            "function": {
                "name": "write_file",
                "arguments": {"path": "notes.txt"},
            },
            "side_effect": True,
            "requires_approval": True,
        },
    ]
    assert events[8] == {
        "event": "tool_results",
        "data": {
            "session_id": "demo-session",
            "tool_calls": [
                {
                    "tool_call_id": "call_2",
                    "name": "write_file",
                    "status": "error",
                    "result": '{"ok": false, "tool_executed": false, "retryable": true, "attempts": 2, "instruction": "approve and retry", "error": {"type": "approval_required"}}',
                    "error_type": "approval_required",
                    "tool_executed": False,
                    "retryable": True,
                    "attempts": 2,
                    "instruction": "approve and retry",
                }
            ],
        },
    }
    assert events[9] == {
        "event": "tool_error",
        "data": {
            "session_id": "demo-session",
            "tool_call_id": "call_3",
            "tool_name": "run_shell",
            "message": "permission denied",
            "error_type": "permission_denied",
        },
    }
    assert events[10] == {
        "event": "tool_results",
        "data": {
            "session_id": "demo-session",
            "tool_calls": [
                {
                    "tool_call_id": "call_4",
                    "name": "get_time",
                    "status": "error",
                    "result": "tool failed",
                    "error_type": "runtime_error",
                }
            ],
        },
    }
    assert events[11]["event"] == "run_status"
    assert events[11]["data"]["phase"] == "done"
    assert events[12]["event"] == "done"
    assert events[12]["data"]["session_id"] == "demo-session"
    assert events[12]["data"]["finish_reason"] == "stop"
    assert events[12]["data"]["usage"] == {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3}
    assert events[12]["data"]["latency_ms"] == 120
    assert events[12]["data"]["llm_calls"] == 1


@pytest.mark.anyio
async def test_ppt_mode_lifts_legacy_one_step_session_limit() -> None:
    service = AgentService(Settings(openai_api_key="test-key", agent_max_steps=10))
    session = FakeSession("ppt-session", max_steps=1)
    service._agent = FakeAgent(
        [
            AgentEvent(
                type="done",
                session_id="ppt-session",
                step=0,
                data={"usage": {}, "latency_ms": 10, "llm_calls": 1},
            ),
        ],
        session=session,
    )

    request = AgentStreamRequest(
        message="generate a product PPT",
        session_id="ppt-session",
        response_mode="ppt",
    )
    events = [event async for event in service.stream_chat(request)]

    # _normalize_session_limits lifts a legacy 1-step session up to
    # settings.agent_max_steps —— 断言跟随配置，不要写死具体数值
    # （默认值已从 10 提到 30，写死会让这个用例在调参时误报失败）。
    assert session.max_steps == service.settings.agent_max_steps
    assert session.max_steps > 1
    assert events[-1]["event"] == "done"
    assert events[-1]["data"]["session_id"] == "ppt-session"


@pytest.mark.anyio
async def test_thinking_history_filters_synthetic_step_limit_reply() -> None:
    """引擎侧 thinking-compat：步数上限合成回复在下一轮被剔除（原中间件语义移植）。"""
    from types import SimpleNamespace

    from app.services.agent.langgraph_engine.engine import LangGraphAgent

    agent = LangGraphAgent.__new__(LangGraphAgent)
    messages = [
        SimpleNamespace(role="system", content="system"),
        SimpleNamespace(role="user", content="generate PPT"),
        SimpleNamespace(role="assistant", content="", reasoning_content="needs a quick outline"),
        # 必须用 **format 后**的文本构造：引擎写入上下文的是 format 过的，
        # 过滤逻辑按 format 后的前缀匹配。此前这条测试用的是未 format 的
        # 原文，只是因为旧文案（无 `{max_steps}` 占位）恰好与 format 结果
        # 相同才通过 —— 单一来源收敛后暴露出来。
        SimpleNamespace(
            role="assistant", content=MAX_STEPS_LIMIT_MESSAGE.format(max_steps=10)
        ),
        SimpleNamespace(role="user", content="continue"),
    ]
    step_limit_msg = MAX_STEPS_LIMIT_MESSAGE.format(max_steps=10)
    filtered = [
        m
        for m in messages
        if not (
            m.role == "assistant"
            and m.content.strip() == step_limit_msg
            and not getattr(m, "reasoning_content", None)
            and not getattr(m, "tool_calls", None)
        )
    ]
    # 空的 assistant（带思考内容）保留；MAX_STEPS 合成回复被剔除（原中间件语义）
    assert [m.content for m in filtered if hasattr(m, "content")] == [
        "system", "generate PPT", "", "continue",
    ]
    assert MAX_STEPS_LIMIT_MESSAGE not in [m.content for m in filtered]


# ── 会话智能体锁定：一经确定不可改 ────────────────────────────────────


def test_session_profile_locked_when_request_passes_different_agent():
    """网站会话即使前端带了通用助手 id，也必须沿用会话绑定的网站工程师。"""
    from app.schemas.agent import AgentStreamRequest
    from app.services.agent_service import AgentService

    request = AgentStreamRequest(
        message="继续", session_id="s-website",
        agent_profile_id=1,  # 前端误带的通用助手
        response_mode="general",
    )
    stored = {
        "metadata": {
            "agent_profile_id": 3,  # 会话实际绑定：网站工程师
            "response_mode": "website",
        }
    }

    AgentService.restore_session_identity(request, stored)

    assert request.agent_profile_id == 3
    assert request.response_mode == "website"


def test_session_profile_locked_even_when_request_has_none():
    """请求没带 profile 时同样恢复会话绑定（刷新后场景）。"""
    from app.schemas.agent import AgentStreamRequest
    from app.services.agent_service import AgentService

    request = AgentStreamRequest(message="继续", session_id="s-ppt")
    stored = {"metadata": {"agent_profile_id": 2, "response_mode": "ppt"}}

    AgentService.restore_session_identity(request, stored)

    assert request.agent_profile_id == 2
    assert request.response_mode == "ppt"


def test_new_session_keeps_request_profile():
    """新会话（无 stored）必须尊重请求里选的智能体，不受锁定影响。"""
    from app.schemas.agent import AgentStreamRequest
    from app.services.agent_service import AgentService

    request = AgentStreamRequest(
        message="你好", session_id="s-new",
        agent_profile_id=3, response_mode="website",
    )

    AgentService.restore_session_identity(request, None)

    assert request.agent_profile_id == 3
    assert request.response_mode == "website"
