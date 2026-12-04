import {
  AgentToolCall, AgentToolResult, AgentToolError,
  AgentServiceOptions, StreamState,
  AgentSessionState, AgentRunStatus, AgentPptArtifact,
  AgentWebsiteArtifact, AgentSheetArtifact, AgentDocumentArtifact,
  AgentApproval,
  UserInputRequest, ApiApprovalRequest,
  mapToolCalls, mapToolResults, mapToolError, mergeToolCalls,
  normalizeAgentError,
} from './shared';
import { ToolCall } from '../../types';
import { ApiError } from '../apiClient';
import { unwrapChartMessage as normalizeChartMessage } from '../backendMessageMapper';
import { invalidateSessionArtifacts } from './api';

/**
 * SSE 事件名联合类型（§8.16）。
 *
 * 与后端 17 个事件一一对应（含 keepalive）。改成联合类型而不是裸 `string`
 * 的价值在于：后端新增事件时，下面的 `if` 链末尾的穷尽性检查会**编译报错**
 * —— 而不是静默忽略（用户只看到"某些东西不出现"）。
 */
export type AgentEventName =
  | 'session'
  | 'run_status'
  | 'delta'
  | 'reasoning_delta'
  | 'chart'
  | 'a2ui'
  | 'tool_calls'
  | 'tool_results'
  | 'tool_error'
  | 'approval_required'
  | 'api_approval_required'
  | 'user_input_required'
  | 'user_decision'
  | 'artifact_ready'
  | 'done'
  | 'error'
  | 'keepalive';

const KNOWN_EVENTS: ReadonlySet<string> = new Set<AgentEventName>([
  'session', 'run_status', 'delta', 'reasoning_delta', 'chart', 'a2ui',
  'tool_calls', 'tool_results', 'tool_error', 'approval_required',
  'api_approval_required', 'user_input_required', 'user_decision',
  'artifact_ready', 'done', 'error', 'keepalive',
]);

/**
 * 单个 SSE 事件分发（协议与旧手写实现完全一致）。
 * error 事件直接抛出，由 fetchEventSource 的 onerror 透传给调用方。
 *
 * 导出：分发协议本身是纯函数（只改 state / 触发回调），SSE 通道的
 * 回归测试直接喂事件即可，不必拉起 fetchEventSource。
 */
export function applyAgentEvent(
  event: AgentEventName | (string & {}),
  raw: unknown,
  options: AgentServiceOptions,
  state: StreamState,
): void {
  const payload = raw as Record<string, unknown>;

  if (event === 'session' && typeof payload.session_id === 'string') {
    state.sessionId = payload.session_id;
    state.sessionState = payload as unknown as AgentSessionState;
    options.onSessionState?.(state.sessionState);
    return;
  }

  if (event === 'delta') {
    const delta = typeof payload.content === 'string' ? payload.content : '';
    state.text += delta;
    // 运行预算随流透出
    if (typeof payload.step === 'number' || typeof payload.max_steps === 'number') {
      options.onBudget?.({
        step: typeof payload.step === 'number' ? payload.step : undefined,
        maxSteps: typeof payload.max_steps === 'number' ? payload.max_steps : undefined,
      });
    }
    options.onDelta?.(delta, state.text);
    return;
  }

  if (event === 'reasoning_delta') {
    const delta = typeof payload.content === 'string' ? payload.content : '';
    state.reasoningText += delta;
    options.onReasoningDelta?.(delta, state.reasoningText);
    return;
  }

  if (event === 'run_status') {
    options.onRunStatus?.(payload as unknown as AgentRunStatus);
    return;
  }

  if (event === 'chart') {
    // 数据图表是独立通道：ECharts option 不是 A2UI 组件树，
    // 混进 MessageProcessor 会被 zod 拒绝（Invalid v0.9 message）。
    //
    // 后端下发的每条消息是 {version, chart:{title, option}} 包裹格式，
    // 必须解包成 {title, option} 再存 —— 之前漏了解包，ChartMessage 拿到的
    // title/option 全是 undefined，实时渲染出来就是一张空白卡片
    // （而刷新恢复路径做过解包，症状成了"实时空白、刷新反而正常"）。
    const incoming = (Array.isArray(payload.messages) ? payload.messages : [])
      .map(normalizeChartMessage)
      .filter((c): c is { title?: string; option: unknown } => c !== null);
    if (incoming.length > 0) {
      state.chartMessages = [...(state.chartMessages ?? []), ...incoming];
      options.onChartMessages?.(state.chartMessages);
    }
    return;
  }

  if (event === 'a2ui') {
    // 界面消息是**累积**的：智能体可能先发 createSurface，再分批补组件。
    // 前端保留整条序列交给 MessageProcessor 顺序消费，不做增量合并 ——
    // 协议本身就是按序应用的，交给它处理比我们猜状态可靠。
    const incoming = Array.isArray(payload.messages) ? payload.messages : [];
    if (incoming.length > 0) {
      state.a2uiMessages = [...(state.a2uiMessages ?? []), ...incoming];
      options.onA2uiMessages?.(state.a2uiMessages);
    }
    return;
  }

  if (event === 'artifact_ready') {
    // 有新产物落地 → 立刻失效制品缓存（§5.3）：
    // `getSessionArtifacts` 带 1.5s 短 TTL 去重，不失效的话用户刚生成完
    // 表格再打开面板会命中旧结果（看不到新产物）。
    invalidateSessionArtifacts(options.sessionId);
    const artifactPayload = payload as Record<string, unknown>;
    if (artifactPayload.type === 'website') {
      state.websiteArtifact = artifactPayload as unknown as AgentWebsiteArtifact;
      options.onWebsiteArtifact?.(state.websiteArtifact);
    } else if (artifactPayload.type === 'spreadsheet') {
      state.sheetArtifact = artifactPayload as unknown as AgentSheetArtifact;
      options.onSheetArtifact?.(state.sheetArtifact);
    } else if (artifactPayload.type === 'document') {
      state.documentArtifact = artifactPayload as unknown as AgentDocumentArtifact;
      options.onDocumentArtifact?.(state.documentArtifact);
    } else {
      state.pptArtifact = payload as unknown as AgentPptArtifact;
      options.onPptArtifact?.(state.pptArtifact);
    }
    return;
  }

  if (event === 'tool_calls' && Array.isArray(payload.tool_calls)) {
    state.toolCalls = mergeToolCalls(state.toolCalls, mapToolCalls(payload.tool_calls as AgentToolCall[]));
    options.onToolCalls?.(state.toolCalls);
    return;
  }

  if (event === 'tool_results' && Array.isArray(payload.tool_calls)) {
    state.toolCalls = mergeToolCalls(state.toolCalls, mapToolResults(payload.tool_calls as AgentToolResult[]));
    options.onToolCalls?.(state.toolCalls);
    return;
  }

  if (event === 'tool_error') {
    state.toolCalls = mergeToolCalls(state.toolCalls, [mapToolError(payload as AgentToolError)]);
    options.onToolCalls?.(state.toolCalls);
    return;
  }

  if (event === 'user_input_required') {
    options.onUserInputRequired?.(payload as unknown as UserInputRequest);
    return;
  }

  if (event === 'approval_required') {
    const approval = payload as unknown as AgentApproval;
    state.toolCalls = mergeToolCalls(state.toolCalls, [
      {
        id: approval.tool_call_id,
        name: approval.tool_name || '工具调用',
        status: 'approval_required',
        approvalId: approval.approval_id,
        arguments: approval.arguments,
        result: approval.arguments ? JSON.stringify(approval.arguments, null, 2) : undefined,
      },
    ]);
    options.onToolCalls?.(state.toolCalls);
    return;
  }

  if (event === 'api_approval_required') {
    // 复用工具审批 UI：将 API 审批转为工具审批格式
    const apiApproval = payload as ApiApprovalRequest;
    const fakeApprovalId = `api_${Date.now()}`;
    state.toolCalls = mergeToolCalls(state.toolCalls, [
      {
        id: fakeApprovalId,
        name: `${apiApproval.system_name} → ${apiApproval.api_display_name}`,
        status: 'approval_required',
        approvalId: fakeApprovalId,
        arguments: { method: apiApproval.method, path: apiApproval.path },
        result: apiApproval.message,
        isApiApproval: true as const,
      } as ToolCall,
    ]);
    options.onToolCalls?.(state.toolCalls);
    return;
  }

  if (event === 'user_decision') {
    options.onUserDecision?.(payload);
    return;
  }

  if (event === 'error') {
    // 锁死失败标记：某些后端在 error 之后仍会补发 done，若不记录来源，
    // done 会把 finishReason 覆盖成 'stop'，前端误判成功（错误事件穿透）。
    state.errorEventReceived = true;
    // 对齐 apiClient 的错误类型：message 为归一化后的用户可读信息，detail 保留原始负载
    throw new ApiError(
      0,
      payload.message ?? payload,
      normalizeAgentError(
        typeof payload.message === 'string' ? payload.message : undefined,
        typeof payload.error_type === 'string' ? payload.error_type : undefined,
      ),
    );
  }

  if (event === 'done') {
    // error 事件优先：后端偶发在 error 后补发 done，不能被覆盖成成功。
    if (!state.errorEventReceived) {
      state.finishReason = typeof payload.finish_reason === 'string' ? payload.finish_reason : 'stop';
    }
    state.sessionState = payload as unknown as AgentSessionState;
    options.onSessionState?.(state.sessionState);
  }

  // ── 穷尽性检查（§8.16）──────────────────────────────────────────────
  //
  // 为什么需要：上面是一条 `if` 链，后端**新增一个事件**时前端会静默忽略
  // —— 用户看到的是"某些东西不出现"，没有任何报错。这个赋值让新增事件
  // 变成**编译错误**：往 `AgentEventName` 加名字而忘了在这里处理，
  // `tsc` 立刻报 not assignable to `never`。
  //
  // 注意：参数类型含 `(string & {})`（允许未知事件名进来做兜底），
  // 直接断言 `never` 会失败。做法：先用 KNOWN_EVENTS 收窄到联合类型，
  // 再对「已声明但没在上面处理」的成员做断言 —— 这里显式列出上面
  // 已处理的名字，漏掉的那个就是编译错误。
  if (KNOWN_EVENTS.has(event)) {
    type Handled =
      | 'keepalive' | 'session' | 'delta' | 'reasoning_delta' | 'run_status'
      | 'chart' | 'a2ui' | 'artifact_ready' | 'tool_calls' | 'tool_results'
      | 'tool_error' | 'user_input_required' | 'approval_required'
      | 'api_approval_required' | 'user_decision' | 'error' | 'done';
    // 若 AgentEventName 新增了成员而没加进 Handled，下面这行会报
    // `Type '"new_thing"' is not assignable to type 'never'`。
    const _exhaustive: never = event as Exclude<AgentEventName, Handled>;
    void _exhaustive;
  } else {
    // 运行时兜底（§8.16）：编译期管住「已声明但没处理」，
    // 但后端可能部署了比前端新的版本、推来前端还不认识的事件名。
    // 静默忽略会让排障完全没有线索 —— 留一条 warn 暴露协议漂移。
    // 不抛错：未知事件不该让整条流失败（可能是新增的辅助事件）。
    console.warn('未知事件', event);
  }
}
