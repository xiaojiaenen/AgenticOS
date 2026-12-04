import { describe, it, expect, vi } from 'vitest';
import { applyAgentEvent, type AgentEventName } from '../agent/events';
import { AgentServiceOptions, StreamState } from '../agent/shared';

// 编译期穷尽性：这个数组必须是 AgentEventName 的完整枚举，
// 新增事件名到联合但忘记加进 KNOWN_EVENTS 时，satisfies 会报错。
const ALL_EVENT_NAMES = [
  'session', 'run_status', 'delta', 'reasoning_delta', 'chart', 'a2ui',
  'tool_calls', 'tool_results', 'tool_error', 'approval_required',
  'api_approval_required', 'user_input_required', 'user_decision',
  'artifact_ready', 'done', 'error', 'keepalive',
] as const satisfies readonly AgentEventName[];

function makeState(): StreamState {
  return { sessionId: 'test-session', text: '', reasoningText: '', toolCalls: [], finishReason: null };
}
function makeOptions(): AgentServiceOptions {
  return { sessionId: 'test-session' };
}

describe('SSE 事件协议契约', () => {
  it('事件名联合是完整枚举（编译期 + 运行时）', () => {
    expect(ALL_EVENT_NAMES.length).toBe(17);
    // 每个事件都能被分发而不抛（error 除外，它按契约抛 ApiError）
    for (const name of ALL_EVENT_NAMES) {
      if (name === 'error') continue;
      expect(() => applyAgentEvent(name, {}, makeOptions(), makeState())).not.toThrow();
    }
  });

  it('未知事件不静默忽略（console.warn 可见协议漂移）', () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    applyAgentEvent('totally_new_event', {}, makeOptions(), makeState());
    expect(warn).toHaveBeenCalledWith(
      expect.stringContaining('未知事件'),
      'totally_new_event',
    );
    warn.mockRestore();
  });

  it('keepalive 不改变任何状态', () => {
    const state = makeState();
    state.text = '已有内容';
    applyAgentEvent('keepalive', {}, makeOptions(), state);
    expect(state.text).toBe('已有内容');
    expect(state.finishReason).toBeNull();
  });
});
