"""跨端 SSE 事件名契约（前端 `AgentEventName` ↔ 后端 orchestrator）。

背景（2026-12-04）：SSE 事件名此前是散落在 orchestrator 里的字符串字面量，
前端 events.ts 是另一份手写 if 链 —— 两边任一侧改名/新增，另一侧**静默
忽略**，没有任何检查会红。

本测试从 orchestrator 源码里抽出所有 `"event": "<name>"` 字面量，
断言它们都在已知集合内；该集合必须与前端 `AgentEventName` 联合一致
（前端侧由 `eventsProtocol.test.ts` 用 `satisfies` 锁死）。
"""
from __future__ import annotations

import re
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1] / "app"

#: SSE 事件名会由多个模块发出（orchestrator 发主链路，a2ui/chart 由
#: 工具产出侧发，api_approval/user_decision 由交互协调器发），所以扫描
#: 整个 app 目录而不是单个文件。
#:
#: 与 frontend/src/services/agent/events.ts 的 AgentEventName 联合保持一致。
KNOWN_SSE_EVENTS = frozenset({
    "session",
    "run_status",
    "delta",
    "reasoning_delta",
    "chart",
    "a2ui",
    "tool_calls",
    "tool_results",
    "tool_error",
    "approval_required",
    "api_approval_required",
    "user_input_required",
    "user_decision",
    "artifact_ready",
    "done",
    "error",
    "keepalive",
})


def _app_sources() -> list[str]:
    out: list[str] = []
    for path in APP_ROOT.rglob("*.py"):
        try:
            out.append(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
    return out


def _strict_event_keys() -> set[str]:
    """严格口径：只认 ``{"event": "<name>"}`` —— SSE 帧的实际判别键。

    用于「有没有发出未知事件」的检查（`"type"` 键太泛，会混进
    image/text/function 等非事件字段）。
    """
    found: set[str] = set()
    for src in _app_sources():
        # 事件名可能含数字（`a2ui`），字符类必须带上 0-9
        found |= set(re.findall(r'"event":\s*"([a-z0-9_]+)"', src))
    return found


def _all_mentions() -> set[str]:
    """宽松口径：``event`` 键 + ``type`` 键 + 交互枚举映射表。

    用于「已知事件是否真的被发出」的反向检查 —— 有些事件（a2ui / chart /
    api_approval_required / user_decision / user_input_required）由工具或
    协调器先构事件体，再由 SSE 层统一包装，源码里是 `"type":` 而非
    `"event":`。
    """
    found = _strict_event_keys()
    for src in _app_sources():
        found |= set(re.findall(r'"type":\s*"([a-z0-9_]+)"', src))
        found |= set(re.findall(r'InteractionKind\.[A-Z_]+:\s*"([a-z0-9_]+)"', src))
        # session_artifacts 的 kind 列表：a2ui / chart 等事件名由 kind 动态
        # 拼出（`append("a2ui", ...)` → SSE 层包成 `event: a2ui`），
        # 源码里没有 `"event": "a2ui"` 字面量。
        found |= set(re.findall(r'\.append\(\s*"([a-z0-9_]+)"\s*,', src))
        for block in re.findall(r"KINDS\s*=\s*\(([^)]*)\)", src):
            found |= set(re.findall(r'"([a-z0-9_]+)"', block))
    return found


def test_orchestrator_only_emits_known_events():
    declared = _strict_event_keys()
    unknown = declared - KNOWN_SSE_EVENTS
    assert not unknown, (
        f"orchestrator 产出了未知 SSE 事件名：{sorted(unknown)}。"
        "请同步更新 frontend/src/services/agent/events.ts 的 AgentEventName"
        "与 KNOWN_EVENTS，否则前端会静默忽略这些事件。"
    )


def test_known_events_are_actually_emitted():
    """反向检查：已知集合里不该有「从来不发」的死事件名。"""
    declared = _all_mentions()
    dead = KNOWN_SSE_EVENTS - declared
    assert not dead, f"这些事件名在整个后端从未被发出（死契约）：{sorted(dead)}"


def test_frontend_event_union_matches():
    """前端 AgentEventName 联合必须覆盖后端所有事件名。"""
    frontend_events = (
        Path(__file__).resolve().parents[2]
        / "frontend"
        / "src"
        / "services"
        / "agent"
        / "events.ts"
    )
    if not frontend_events.is_file():
        # 前端目录不存在的环境（纯后端 CI）跳过
        return
    src = frontend_events.read_text(encoding="utf-8")
    union_block = re.search(
        r"export type AgentEventName\s*=(.*?);",
        src,
        re.DOTALL,
    )
    assert union_block, "未找到 AgentEventName 类型定义"
    # 事件名可能含数字（a2ui），字符类要带 0-9
    frontend_names = set(re.findall(r"'([a-z0-9_]+)'", union_block.group(1)))
    missing = _strict_event_keys() - frontend_names
    assert not missing, (
        f"后端发出但前端联合里缺失的事件：{sorted(missing)}"
    )
