import { useState, useRef, useCallback, useEffect } from 'react';
import { Message, Session, Attachment, Artifact } from '../types';
import {
  sendMessageStream,
  generateTitle,
  submitApprovalDecision,
  submitUserDecision,
  submitApiApproval,
  AgentSessionState,
  AgentPptArtifact,
  AgentWebsiteArtifact,
  AgentSheetArtifact,
  AgentDocumentArtifact,
  AgentRunStatus,
  UserInputRequest,
  ApiApprovalRequest,
} from '../services/agentService';
import { AgentProfile } from '../services/agentProfileService';
import { uploadFiles } from '../services/fileService';
import { useActivityNoticeStore, useFileUploadStore } from '@/stores/activityStores';
import { MODE_SYSTEM_PROMPTS } from '../constants/modePrompts';
import { UserDecision, normalizeDecision } from '../components/chat/DecisionPanel';
import { useChatStore } from '../stores/chatStore';
import { pptMessageArtifact, websiteMessageArtifact } from '../lib/artifactSnapshots';
import { toast } from 'sonner';
import { syncTextBlocks, syncReasoningBlocks, syncToolBlocks } from '../lib/messageBlocks';

// ---------------------------------------------------------------------------
// extracted helpers
// ---------------------------------------------------------------------------

/**
 * 把「已上传的文件」转成消息附件。
 *
 * **不再用 `URL.createObjectURL`**（2026-12-04）：blob URL 的生命周期绑在
 * 创建它的页面实例上，此前只在组件卸载时统一 revoke。用户切走页面再回来、
 * 或刷新后从 localStorage 恢复消息时，blob 已失效而消息里还留着它 →
 * 图片裂开。改成服务端 URL：由 `/sessions/{sid}/uploads/{filename}` 按会话
 * 归属鉴权读盘，刷新/重挂载都能正常显示。
 *
 * 上传结果里的 `filename` 是服务端存储名（带 id 前缀），`name` 保留用户
 * 原始文件名用于展示。
 */
function buildAttachments(
  uploaded: { filename: string; file_path: string; rel_path?: string | null }[],
  originalNames: string[],
  sessionId: string,
): Attachment[] {
  return uploaded.map((r, index) => {
    const original = originalNames[index] ?? r.filename;
    const mime = guessMime(original);
    return {
      name: original,
      type: mime,
      // 非图片不需要预览，留空避免无意义的网络请求
      url: mime.startsWith('image/')
        ? `/api/v1/agent/sessions/${encodeURIComponent(sessionId)}/uploads/${encodeURIComponent(r.filename)}`
        : '',
    };
  });
}

/** 按扩展名猜 MIME（前端不读 File 对象了，只能从文件名推）。 */
function guessMime(filename: string): string {
  const ext = filename.toLowerCase().split('.').pop() ?? '';
  const map: Record<string, string> = {
    png: 'image/png',
    jpg: 'image/jpeg',
    jpeg: 'image/jpeg',
    webp: 'image/webp',
    gif: 'image/gif',
    svg: 'image/svg+xml',
    bmp: 'image/bmp',
  };
  return map[ext] ?? 'application/octet-stream';
}

/** 本轮「停止」后收尾会话消息：拒绝悬挂审批 + 给空气泡补占位文字。
 *
 * 为什么需要补占位：agent 是多轮工具循环，停止发生在循环中间时，最后一条
 * assistant 往往只有过渡 content（'\n\n' 之类）或干脆为空、只剩 tool_calls。
 * 工具链折叠后气泡里就没有任何文字 —— 用户看到的是「停完之后一片空白」。
 * 有思考内容的气泡不用补（思考本身就是可见内容）。
 */
export function markStoppedTurn(messages: Message[]): Message[] {
  const next = messages.map((message) =>
    message.toolCalls?.some((t) => t.status === 'approval_required')
      ? {
          ...message,
          toolCalls: message.toolCalls.map((t) =>
            t.status === 'approval_required'
              ? {
                  ...t,
                  status: 'rejected' as const,
                  result: t.result ?? '生成已被用户停止，审批请求自动取消。',
                }
              : t
          ),
        }
      : message
  );

  // 找到本轮最后一条模型消息；只有它是「空泡」时才补占位
  for (let i = next.length - 1; i >= 0; i -= 1) {
    const message = next[i];
    if (message.role === 'user') break; // 本轮还没产出任何模型消息
    if (message.role !== 'model') continue;
    const hasText = Boolean(message.text?.trim());
    const hasReasoning = Boolean(message.reasoningText?.trim());
    const hasArtifacts =
      (message.a2uiMessages?.length ?? 0) > 0 || (message.chartMessages?.length ?? 0) > 0;
    if (!hasText && !hasReasoning && !hasArtifacts) {
      next[i] = { ...message, text: '（已停止）' };
    }
    break;
  }
  return next;
}

/**
 * 流结束（正常 / 出错 / 停止）后清理悬挂决策卡片：只清指定会话的，
 * 不误伤其它并行会话；无 session_id 的旧决策按 targetId 无法归属，保留。
 */
export function pruneDecisionsForSession<T extends { decision_id: string; session_id?: string }>(
  decisions: T[],
  sessionId: string | null,
): T[] {
  if (!sessionId) return decisions;
  const next = decisions.filter((d) => d.session_id !== sessionId);
  return next.length === decisions.length ? decisions : next;
}

async function prepareUploadedFiles(
  files: File[],
  onStatus: (label: string) => void,
  sessionId?: string | null,
  signal?: AbortSignal,
  onAbort?: () => void,
): Promise<{ filename: string; file_path: string; rel_path?: string | null }[]> {
  onStatus('正在上传文件');
  // 上传进度条：真实字节进度（XHR onprogress），多文件聚合，支持中止
  const uploadStore = useFileUploadStore.getState();
  uploadStore.begin(
    files.map((f) => ({ name: f.name, total: f.size })),
    onAbort,
  );
  try {
    const results = await uploadFiles(
      files,
      (index, fraction) => uploadStore.setProgress(index, fraction),
      sessionId,
      signal,
    );
    // rel_path 必须透传：作用域文件工具只接受工作区相对路径，
    // 丢了它模型拿到的就是容器绝对路径，file_to_md 等全部失败。
    return results.map((r) => ({
      filename: r.filename,
      file_path: r.file_path,
      rel_path: r.rel_path ?? null,
    }));
  } finally {
    uploadStore.finish();
  }
}

interface UseChatStreamDeps {
  sessions: Session[];
  currentSessionId: string | null;
  currentSession: Session | null;
  chatMode: 'general' | 'ppt' | 'website' | 'email' | 'bigdata' | 'office';
  /** PPT 视觉风格 id（与配色主题正交；仅 ppt 模式生效，空串=让模型自选） */
  visualStyle?: string;
  /** 会话级审批模式 */
  approvalMode: 'ask' | 'auto' | 'full';
  selectedAgentProfileId: number | null;
  selectedAgent: AgentProfile | null;
  setSessions: React.Dispatch<React.SetStateAction<Session[]>>;
  setCurrentSessionId: React.Dispatch<React.SetStateAction<string | null>>;
  applySessionState: (sessionId: string, state: AgentSessionState) => void;
  setArtifact: (artifact: Artifact | null) => void;
  setInputValue: (value: string) => void;
  onUserInputRequired?: (input: UserInputRequest) => void;
  onApiApprovalRequired?: (approval: ApiApprovalRequest) => void;
}

/**
 * 按事件到达顺序维护消息的有序内容块。
 * 正文与思考各自续写自己的块；若中间夹了工具调用，则自动开新块。
 * 每个块存该块的累计全文，因此块内文本始终自洽。
 */
function mergeOrderedBlocks(
  message: Message,
  delta: { fullText: string } | null,
  reasoning: string | null,
): { blocks?: Message['blocks'] } {
  if (!delta && reasoning == null) return {};
  let blocks = message.blocks || [];
  // message.text / reasoningText 是上一轮的累计全文，其长度即"已消费字符数"，
  // 传进去让块只保存本次新增的增量，避免 ReAct 多轮重复渲染全量文本
  if (delta) blocks = syncTextBlocks(blocks, delta.fullText, (message.text || '').length);
  if (reasoning != null) {
    blocks = syncReasoningBlocks(blocks, reasoning, (message.reasoningText || '').length);
  }
  return { blocks };
}

/**
 * 跨组件实例存活的流控制器（模块级单例）。
 *
 * Chat 页面在用户切到别的路由时会卸载，但 AI 回复不该因此中断：
 * 数据写的是全局 zustand（sessions / runStatus 都在 store），只要流继续跑，
 * 切回来就能看到完整结果。把 abort 控制器/活跃流集合放到模块级，
 * 新挂载的 Chat 能继续控制这些后台流（停止按钮仍有效）。
 */
const globalAbortControllers = new Map<string, AbortController>();
const globalActiveStreamSessionIds = new Set<string>();
const globalUserStoppedSessionIds = new Set<string>();

/** 仅供测试隔离：清空模块级流状态（生产代码不要调用）。 */
export function _resetGlobalStreamStateForTest(): void {
  for (const controller of globalAbortControllers.values()) controller.abort();
  globalAbortControllers.clear();
  globalActiveStreamSessionIds.clear();
  globalUserStoppedSessionIds.clear();
  try {
    useChatStore.getState().setActiveStreamIds(new Set());
  } catch {
    /* store 尚未初始化 */
  }
}

export function useChatStream({
  sessions,
  currentSessionId,
  currentSession,
  chatMode,
  visualStyle = '',
  approvalMode,
  selectedAgentProfileId,
  selectedAgent,
  setSessions,
  setCurrentSessionId,
  applySessionState,
  setArtifact,
  setInputValue,
  onUserInputRequired,
  onApiApprovalRequired,
}: UseChatStreamDeps) {
  // isLoading 按会话隔离：记录正在加载的会话 ID
  const [loadingSessionId, setLoadingSessionId] = useState<string | null>(null);
  // error / pendingDecisions / runStatus 已迁入 zustand chatStore（R3-2），
  // setter 保持 React dispatch 契约，本 hook 内部逻辑不变
  const error = useChatStore((s) => s.streamError);
  const setError = useChatStore((s) => s.setStreamError);
  const pendingDecisions = useChatStore((s) => s.pendingDecisions);
  const setPendingDecisions = useChatStore((s) => s.setPendingDecisions);
  /** 流结束（正常/出错/停止）后清理悬挂决策卡片，只清指定会话，不动其它并行会话。 */
  const clearDecisionsForSession = useCallback(
    (sessionId: string | null) => {
      if (!sessionId) return;
      setPendingDecisions((prev) => pruneDecisionsForSession(prev, sessionId));
    },
    [setPendingDecisions],
  );
  const runStatus = useChatStore((s) => s.runStatus);
  const setRunStatus = useChatStore((s) => s.setRunStatus);

  // 按会话管理 AbortController：**切换会话不能 abort 正在跑的那一轮**。
  // ref 指向模块级单例：Chat 切页卸载后流继续跑，重新挂载仍能控制后台流。
  // 只有「停止」按钮才允许 abort —— 组件卸载不再中断（用户要求切页回来继续流式）。
  const abortControllersRef = useRef<Map<string, AbortController>>(globalAbortControllers);
  // 当前活跃流对应的会话 ID 集合（含后端重命名前后的 ID）
  const activeStreamSessionIdsRef = useRef<Set<string>>(globalActiveStreamSessionIds);
  // 用户主动点「停止」的会话：收尾时不再误报「连接意外中断」
  // （中断是预期结果，只有非用户触发的 interrupted 才是真的网络问题）。
  const userStoppedSessionsRef = useRef<Set<string>>(globalUserStoppedSessionIds);
  // 把「正在流式」的会话集合投影到全局 store：侧栏呼吸点 / 浏览器标题等
  // 环境感知 UI 消费。ref 负责同步读写（事件回调里要即时），store 只做投影。
  const setActiveStreamIds = useChatStore((s) => s.setActiveStreamIds);
  const activeStreamIds = useChatStore((s) => s.activeStreamIds);
  const syncActiveStreams = useCallback(
    () => setActiveStreamIds(new Set(activeStreamSessionIdsRef.current)),
    [setActiveStreamIds],
  );
  // 最新 sessions 引用：handleSend 内部经 ref 读取，避免因依赖 sessions 在流式期间每帧重建回调
  const sessionsRef = useRef(sessions);
  useEffect(() => {
    sessionsRef.current = sessions;
  }, [sessions]);

  // 组件卸载：abort 本 hook 实例发起的所有在途请求。
  //
  // 为什么需要（2026-12-04）：上面的「切换会话不打断流」只覆盖**会话切换**，
  // 但组件真正卸载（离开 /chat 页面、登出）时在途请求必须清理 ——
  // 否则 fetch 连接与 SSE 读循环会挂到页面生命周期之外，白白占着
  // 后端并发槽位，且回调里 setState 会作用到已卸载的组件上。
  //
  // 只 abort 本实例登记的 controller：模块级 `globalAbortControllers` 里
  // 可能还有其它页面实例（或后台）发起的流，不该被这个页面卸载连带杀掉。
  useEffect(() => {
    const controllers = abortControllersRef.current;
    return () => {
      for (const controller of controllers.values()) {
        try {
          controller.abort();
        } catch {
          /* 已 abort / 已释放：忽略 */
        }
      }
      // **不要 clear()**：`abortControllersRef` 直接引用模块级的
      // `globalAbortControllers`（多实例/多标签页共享），清空会把
      // 其它实例仍在跑的流一起抹掉，后续实例也再也找不到自己的 controller。
      // abort 已经让它们终止，条目由各自的收尾逻辑（finally）删除。
    };
  }, []);
  // 流式 Delta 批量更新：每轮流内部自带节流槽位（见 handleSend），
  // 不共享模块级 ref，多会话并发绝不串台。

  // A2UI 提交排队：界面在流式过程中就能点，此时不能并发起新 run
  // （同会话后端有锁，两条流还会互相覆盖同一条助手消息）。
  // 这里先存下动作、停掉当前流，等 isLoading 落下后由下方 effect 真正发出。
  const pendingA2uiRef = useRef<Array<{ text: string; files?: File[] }>>([]);
  const handleSendRef = useRef<
    ((text: string, files?: File[], source?: 'composer' | 'a2ui') => Promise<boolean>) | null
  >(null);
  /** 当前是否处于流式状态（供 handleSend 的守卫读取，避免闭包读到旧值）。 */
  const isLoadingRef = useRef(false);

  // 切换会话：**不打断任何正在运行的流**。
  //
  // 旧实现切走会话就 abort 上一轮的流，导致「原本正在运行的会话一切换就停」
  // —— 后端因此收到 CancelledError，整轮生成作废。现在后台流继续读、继续
  // 写 session 缓存，切回该会话时直接看到完整结果。
  // 这里只把「当前展示的 loading 指示」跟随会话：若正在跑的会话不是当前
  // 会话，界面上的 loading 归当前会话（它自己有没有流由 isLoading 计算）。
  useEffect(() => {
    const active = activeStreamSessionIdsRef.current;
    setLoadingSessionId((prev) => {
      // 当前会话自己就在跑 → 保持
      if (currentSessionId !== null && active.has(currentSessionId)) return prev;
      // 其它会话在后台跑：不把它的 loading 显示到当前会话上
      if (prev !== null && !active.has(prev)) return prev;
      return null;
    });
  }, [currentSessionId]);

  // isLoading：按会话隔离 — 当前会话有活跃流时为 true。
  // 除组件内 loadingSessionId 外，还看 zustand 的 activeStreamIds：
  // 用户切走页面时 Chat 卸载、loadingSessionId 丢失，但后台流仍在跑且
  // 已投影到 store；切回来时靠 store 恢复加载态，不会出现"流在跑却显示空闲"。
  const isLoading =
    (loadingSessionId !== null &&
      (currentSessionId === null || currentSessionId === loadingSessionId)) ||
    (currentSessionId !== null && activeStreamIds.has(currentSessionId));

  // handleSend 会闭包捕获 isLoading，而排队 flush 用的可能是**上一帧**的
  // handleSend（effect 执行顺序早于 ref 更新 effect）。上一帧 isLoading 还是
  // true，排队的动作会被守卫再丢一次 —— 所以守卫读 ref，不读闭包。
  isLoadingRef.current = isLoading;

  // A2UI 排队动作的落地时机：等本轮流真正结束（isLoading 落下）再发。
  // 直接并发会撞上后端同会话的锁，而且两条流的 setSessions 会互相覆盖。
  useEffect(() => {
    if (isLoading) return;
    const queued = pendingA2uiRef.current.splice(0);
    if (queued.length === 0) return;
    // 只发最新一条：连点提交多次时，用户意图是「最后一次提交」。
    const last = queued[queued.length - 1];
    void handleSendRef.current?.(last.text, last.files, 'composer');
  }, [isLoading]);
  const handleStopGeneration = useCallback(() => {
    // 停止按钮作用于**实际在跑的那一轮**，而不是当前屏幕上展示的会话。
    // 后台流场景（用户已切到别的会话）此前会优先取 currentSessionId，结果
    // 啥也没 abort，只在当前会话上留下一堆"已停止"标记，真正的流还在跑。
    const active = activeStreamSessionIdsRef.current;
    const isRunning = (id: string | null): id is string =>
      !!id && active.has(id) && !abortControllersRef.current.get(id)?.signal.aborted;
    const stopKey =
      (currentSessionId && isRunning(currentSessionId) ? currentSessionId : null) ??
      (loadingSessionId && isRunning(loadingSessionId) ? loadingSessionId : null) ??
      // 当前会话没在跑：取最近登记的后台活跃流（Set 的迭代顺序即登记顺序）
      [...active].reverse().find((id) => !abortControllersRef.current.get(id)?.signal.aborted) ??
      // 兜底：active 标记尚未同步时仍按 controller 找
      (currentSessionId && abortControllersRef.current.has(currentSessionId) ? currentSessionId : null) ??
      (loadingSessionId && abortControllersRef.current.has(loadingSessionId) ? loadingSessionId : null);

    if (stopKey) {
      const controller = abortControllersRef.current.get(stopKey);
      controller?.abort();
      // 后端可能重命名 session_id，同一个 controller 会登记在多个 key 下；
      // 全部清掉，并按实例身份识别（绝不误伤同一会话新开启的另一条流）
      const stoppedKeys: string[] = [];
      for (const [key, ctrl] of abortControllersRef.current) {
        if (ctrl === controller) {
          stoppedKeys.push(key);
          abortControllersRef.current.delete(key);
        }
      }
      const stoppedSet = new Set(stoppedKeys.length > 0 ? stoppedKeys : [stopKey]);
      for (const key of stoppedSet) {
        active.delete(key);
        userStoppedSessionsRef.current.add(key);
      }
      setActiveStreamIds(new Set(active));

      // 停在本轮待审批 / 待决策状态时，把悬挂状态清掉：
      // 否则运行已终止，面板却一直挂在消息上（点了也没有响应）。
      setSessions((prev) =>
        prev.map((session) =>
          stoppedSet.has(session.id)
            ? { ...session, messages: markStoppedTurn(session.messages) }
            : session
        )
      );
      setPendingDecisions((prev) =>
        prev.filter((d) => !d.session_id || !stoppedSet.has(d.session_id)),
      );
      setLoadingSessionId((prev) => (prev !== null && stoppedSet.has(prev) ? null : prev));
    }
    setRunStatus({ phase: 'done', label: '正在停止请求' });
  }, [loadingSessionId, currentSessionId, setSessions, setPendingDecisions, setActiveStreamIds, setRunStatus]);

  const handleApprovalDecision = useCallback(
    async (
      approvalId: string,
      status: 'approved' | 'rejected' | 'respond',
      isApiApproval?: boolean,
      allowAll?: boolean,
      modifiedArguments?: Record<string, unknown>,
      response?: string,
    ) => {
      const optimisticStatus = status === 'approved' ? 'approved' : status === 'respond' ? 'responded' : 'rejected';
      const rollbackResult =
        '审批提交失败，已恢复待审批状态。请重试或检查后端服务。';

      // 乐观更新
      setSessions((prev) =>
        prev.map((session) => ({
          ...session,
          messages: session.messages.map((message) => ({
            ...message,
            toolCalls: message.toolCalls?.map((tool) =>
              tool.approvalId === approvalId
                ? {
                    ...tool,
                    status: optimisticStatus,
                    result:
                      status === 'approved'
                        ? allowAll
                          ? '已全部允许，本次会话不再询问。'
                          : '审批已通过，等待工具执行。'
                        : status === 'respond'
                          ? '已代答，答案将回传给 AI。'
                          : '审批已拒绝，工具不会执行。',
                  }
                : tool,
            ),
          })),
        })),
      );

      try {
        if (isApiApproval) {
          if (!currentSessionId) throw new Error('缺少会话 ID');
          await submitApiApproval(currentSessionId, status === 'approved', allowAll);
        } else {
          await submitApprovalDecision(
            approvalId,
            status,
            status === 'approved'
              ? 'approved from AgenticOS UI'
              : status === 'respond'
                ? 'responded from AgenticOS UI'
                : 'rejected from AgenticOS UI',
            modifiedArguments,
            response,
          );
        }
      } catch (err) {
        console.error('Approval error:', err);
        // 失败回滚：恢复 approval_required，保留审批面板
        setSessions((prev) =>
          prev.map((session) => ({
            ...session,
            messages: session.messages.map((message) => ({
              ...message,
              toolCalls: message.toolCalls?.map((tool) =>
                tool.approvalId === approvalId
                  ? {
                      ...tool,
                      status: 'approval_required' as const,
                      result: rollbackResult,
                    }
                  : tool,
              ),
            })),
          })),
        );
        setError('审批提交失败，请检查后端服务。');
        return false;
      }
      return true;
    },
    [setSessions, currentSessionId, setError],
  );

  const handleSend = useCallback(
    /**
     * 发送一条用户消息。
     *
     * ``source`` 用于区分来源：
     * - ``composer``（默认）：输入框发送。流式进行中时直接忽略（防重复提交）。
     * - ``a2ui``：A2UI 界面上的按钮/表单提交。
     *
     * 为什么 A2UI 必须绕开 isLoading 守卫：界面是在**本轮流式过程中**
     * 推给前端的（tool_end 之后立刻下发，让用户先看到界面）。
     * 用户在这个窗口里填表、点提交时 isLoading 还是 true ——
     * 之前统一走 composer 路径，被守卫静默 return false，
     * 表现就是「点了提交按钮完全没反应」，连报错都没有。
     * ``options.newSession``：强制开启一个新会话，忽略当前选中/恢复的旧会话。
     * 首页「开始执行」必须带这个标记 —— 否则刷新页面后 store 里恢复的
     * 旧 currentSessionId 会把新消息追加进老对话（连首页新选的智能体也
     * 被写进老会话，用户看到的就是「改了智能体，老对话跟着变」）。
     */
    async (
      text: string,
      files?: File[],
      source: 'composer' | 'a2ui' = 'composer',
      options?: { newSession?: boolean },
    ): Promise<boolean> => {
      if (!text.trim() && (!files || files.length === 0)) return false;
      const forceNewSession = options?.newSession === true;
      // 本轮实际写入的会话：强制新会话时视为 null（后续走新建分支）
      const targetSessionId = forceNewSession ? null : currentSessionId;
      const streaming = isLoadingRef.current;
      if (source === 'composer' && streaming) return false;
      if (source === 'a2ui' && streaming) {
        // A2UI 界面是在**本轮流式过程中**下发的（tool_end 后立刻推送，
        // 让用户先看到界面）。用户在这个窗口里填完点提交时 isLoading 仍为 true。
        //
        // 不能像 composer 那样直接 return false（那是「点了完全没反应」的根因），
        // 也不能立刻并发发起新 run：后端同一会话持有锁，新 run 会排队到超时，
        // 而且两条流的 setSessions 会互相覆盖同一条助手消息。
        //
        // 做法：停掉当前这一轮（用户已经看到界面了，继续流没意义），
        // 把这条动作排进 pending，等 isLoading 落下后由 flush effect 发出。
        pendingA2uiRef.current.push({ text: text.trim(), files });
        const a2uiKey = currentSessionId ?? loadingSessionId;
        if (a2uiKey) {
          // P1-27：这次 abort 是**程序主动**的（用户点了 A2UI 界面上的提交），
          // 必须在 userStopped 集合里登记，否则收尾逻辑会把它当成
          // 「连接意外中断」弹错误提示 —— 用户每提交一次表单就被吓一次。
          // 与「停止」按钮走同一套登记语义（见 handleStopGeneration）。
          userStoppedSessionsRef.current.add(a2uiKey);
          abortControllersRef.current.get(a2uiKey)?.abort();
          abortControllersRef.current.delete(a2uiKey);
          activeStreamSessionIdsRef.current.delete(a2uiKey);
          syncActiveStreams();
        }
        return true;
      }

      // 清除待处理的决策（用户开始新输入时）
      setPendingDecisions([]);

      const currentText = text.trim();
      const userMessage: Message = {
        id: `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
        role: 'user',
        text: currentText,
        // 附件在**上传完成后**回填（见下方 buildAttachments 调用）：
        // 预览 URL 要用服务端存储名，而存储名只有上传成功才有。
        attachments: undefined,
      };
      const history = sessionsRef.current.find((s) => s.id === targetSessionId)?.messages || [];
      let resolvedSessionId: string = targetSessionId || userMessage.id;
      const getSid = () => resolvedSessionId;
      const assistantMessageId = `${userMessage.id}-assistant`;

      let hasStreamedContent = false;
      let hasAssistantActivity = false;
      let receivedPptArtifact: AgentPptArtifact | undefined;
      let receivedWebsiteArtifact: AgentWebsiteArtifact | undefined;
      let receivedSheetArtifact: AgentSheetArtifact | undefined;
      let receivedDocumentArtifact: AgentDocumentArtifact | undefined;
      const abortController = new AbortController();

      // 本轮流局部节流槽位（不共享全局 ref，多会话并发绝不串台）
      let pendingDelta: { fullText: string; isPpt: boolean } | null = null;
      let pendingReasoning: string | null = null;
      let streamFlushTimer: ReturnType<typeof setTimeout> | null = null;
      // 上一次真正落屏的时间：首包（或停顿后的下一包）立即渲染，
      // 连续 token 则限制在约 12 fps —— Markdown 重解析很贵，逐帧渲染会
      // 把主线程压满，表现成「SSE 早就到了，界面却迟迟不动」。
      let lastFlushAt = 0;
      const MIN_FLUSH_INTERVAL_MS = 80;

      const flushStreamUpdates = () => {
        if (streamFlushTimer !== null) {
          clearTimeout(streamFlushTimer);
          streamFlushTimer = null;
        }
        const delta = pendingDelta;
        const reasoning = pendingReasoning;
        if (!delta && reasoning == null) return;
        pendingDelta = null;
        pendingReasoning = null;
        lastFlushAt = performance.now();
        const activeSid = getSid();
        setSessions((prev) =>
          prev.map((session) =>
            session.id === activeSid
              ? {
                  ...session,
                  updatedAt: Date.now(),
                  messages: session.messages.map((message) =>
                    message.id === assistantMessageId
                      ? {
                          ...message,
                          ...(delta ? { text: delta.fullText } : {}),
                          ...(mergeOrderedBlocks(message, delta, reasoning)),
                          ...(delta?.isPpt
                            ? {
                                pptArtifact:
                                  message.pptArtifact?.status === 'ready' || receivedPptArtifact
                                    ? message.pptArtifact?.status === 'ready'
                                      ? message.pptArtifact
                                      : {
                                          status: 'ready' as const,
                                          artifactId: receivedPptArtifact!.artifact_id,
                                        }
                                    : { status: 'generating' as const },
                              }
                            : {}),
                          ...(reasoning != null ? { reasoningText: reasoning } : {}),
                        }
                      : message,
                  ),
                }
              : session,
          ),
        );
      };

      const scheduleStreamFlush = () => {
        if (streamFlushTimer !== null) return;
        const wait = Math.max(0, MIN_FLUSH_INTERVAL_MS - (performance.now() - lastFlushAt));
        if (wait === 0) {
          // 距上次渲染已经足够久（首包 / 思考停顿后恢复）：立刻落屏，
          // 不让用户先盯着空气泡等一个节流窗口。
          flushStreamUpdates();
          return;
        }
        streamFlushTimer = setTimeout(() => {
          streamFlushTimer = null;
          flushStreamUpdates();
        }, wait);
      };

      // 先登记 abortController、loading 锁与活跃集合（上传大文件期间即可防重提交与点「停止」）
      abortControllersRef.current.set(resolvedSessionId, abortController);
      activeStreamSessionIdsRef.current.add(resolvedSessionId);
      syncActiveStreams();
      setLoadingSessionId(resolvedSessionId);

      try {
        const uploadedFiles = files && files.length > 0
          ? await prepareUploadedFiles(
              files,
              (label) => setRunStatus({ phase: 'thinking', label }),
              resolvedSessionId,
              abortController.signal,
              () => handleStopGeneration(),
            )
          : [];

        // 上传成功 → 用服务端 URL 回填消息附件（刷新/重挂载都能显示）。
        if (uploadedFiles.length > 0) {
          const builtAttachments = buildAttachments(
            uploadedFiles,
            files!.map((f) => f.name),
            resolvedSessionId,
          );
          userMessage.attachments = builtAttachments;
          setSessions((prev) =>
            prev.map((s) =>
              s.id === resolvedSessionId
                ? {
                    ...s,
                    messages: s.messages.map((m) =>
                      m.id === userMessage.id ? { ...m, attachments: builtAttachments } : m,
                    ),
                  }
                : s,
            ),
          );
        }

        queueMicrotask(() => {
          const isPpt = chatMode === 'ppt';
          const isWebsite = chatMode === 'website';
          setRunStatus({
            phase: isPpt ? 'generating_ppt' : 'thinking',
            label: isPpt ? '正在生成 PPT 内容与版式' : '大模型正在思考',
          });
          setInputValue('');
          const activeSid = getSid();
          setSessions((prev) => {
            const assistantMessage: Message = {
              id: assistantMessageId,
              role: 'model',
              text: '',
              createdAt: new Date().toISOString(),
              pptArtifact: isPpt ? { status: 'generating', mode: 'ppt' as const } : undefined,
              websiteArtifact: isWebsite ? { status: 'generating' } : undefined,
            };

            if (!targetSessionId) {
              const newSession: Session = {
                id: activeSid,
                title: currentText.slice(0, 20) + (currentText.length > 20 ? '...' : ''),
                messages: [userMessage, assistantMessage],
                updatedAt: Date.now(),
                mode: chatMode,
                agentProfileId: selectedAgentProfileId,
                agentName: selectedAgent?.name,
              };
              return [newSession, ...prev];
            }
            return prev.map((s) =>
              s.id === targetSessionId
                ? { ...s, messages: [...s.messages, userMessage, assistantMessage], updatedAt: Date.now() }
                : s,
            );
          });

          if (!targetSessionId) {
            setCurrentSessionId(activeSid);
          }
        });

        // 等一帧让界面先渲染消息（乐观更新落屏）再发起请求，350ms 兜底防后台标签页 rAF 饿死。
        await new Promise<void>((resolve) => {
          let settled = false;
          const done = () => {
            if (settled) return;
            settled = true;
            window.clearTimeout(timer);
            resolve();
          };
          const rafId = window.requestAnimationFrame(done);
          const timer = window.setTimeout(() => {
            window.cancelAnimationFrame(rafId);
            done();
          }, 350);
        });

        const stateSessionIdForInput = () => getSid() ?? targetSessionId ?? null;
        const response = await sendMessageStream(currentText, {
          sessionId: getSid(),
          systemPrompt:
            (forceNewSession ? null : currentSession) || selectedAgentProfileId
              ? undefined
              : MODE_SYSTEM_PROMPTS[chatMode],
          responseMode: chatMode,
          visualStyle: visualStyle || undefined,
          agentProfileId: selectedAgentProfileId,
          approvalMode,
          files: uploadedFiles.length > 0 ? uploadedFiles : undefined,
          signal: abortController.signal,
          onSessionState: (state) => {
            const prevSid = getSid();
            applySessionState(prevSid, state);
            if (state.session_id) {
              if (state.session_id !== prevSid) {
                resolvedSessionId = state.session_id;
                setLoadingSessionId((prev) => (prev === prevSid ? state.session_id : prev));
              }
              activeStreamSessionIdsRef.current.add(state.session_id);
              syncActiveStreams();
              if (!abortControllersRef.current.has(state.session_id)) {
                abortControllersRef.current.set(state.session_id, abortController);
              }
            }
          },
          onRunStatus: (status: AgentRunStatus) => {
            const labelMap: Record<string, string> = {
              thinking: '思考中...',
              streaming: '正在回复...',
              generating_ppt: '正在生成 PPT...',
              rendering_ppt: '正在渲染预览...',
              rendering_website: '正在渲染网站...',
              done: '已完成',
              error: '出错了',
            };
            setRunStatus({ phase: status.phase, label: labelMap[status.phase] || status.label });
          },
          onPptArtifact: (pptArtifact) => {
            receivedPptArtifact = pptArtifact;
            const activeSid = getSid();
            const pptLanguage = 'ppt' as const;
            const nextArtifact: Artifact = {
              language: pptLanguage,
              artifactId: pptArtifact.artifact_id,
              html: pptArtifact.html,
              title: pptArtifact.title,
              slideCount: pptArtifact.slide_count,
              theme: pptArtifact.theme,
              sessionId: pptArtifact.session_id || activeSid || undefined,
            };
            setArtifact(nextArtifact);
            setSessions((prev) =>
              prev.map((session) =>
                session.id === activeSid
                  ? {
                      ...session,
                      updatedAt: Date.now(),
                      messages: session.messages.map((message) =>
                        message.id === assistantMessageId
                          ? {
                              ...message,
                              pptArtifact: pptMessageArtifact(pptArtifact),
                            }
                          : message,
                      ),
                    }
                  : session,
              ),
            );
          },
          onChartMessages: (charts) => {
            const activeSid = getSid();
            setSessions((prev) =>
              prev.map((session) =>
                session.id === activeSid
                  ? {
                      ...session,
                      updatedAt: Date.now(),
                      messages: session.messages.map((message) =>
                        message.id === assistantMessageId
                          ? { ...message, chartMessages: charts }
                          : message,
                      ),
                    }
                  : session,
              ),
            );
          },
          onA2uiMessages: (messages) => {
            const activeSid = getSid();
            setSessions((prev) =>
              prev.map((session) =>
                session.id === activeSid
                  ? {
                      ...session,
                      updatedAt: Date.now(),
                      messages: session.messages.map((message) =>
                        message.id === assistantMessageId
                          ? { ...message, a2uiMessages: messages }
                          : message,
                      ),
                    }
                  : session,
              ),
            );
          },
          onDocumentArtifact: (docArtifact) => {
            if (docArtifact.session_id && docArtifact.session_id !== getSid()) return;
            receivedDocumentArtifact = docArtifact;
            setArtifact({
              language: 'document',
              artifactId: docArtifact.artifact_id,
              title: docArtifact.title,
              snapshot: docArtifact.snapshot,
              charCount: docArtifact.char_count ?? 0,
              version: docArtifact.version,
            });
          },
          onSheetArtifact: (wsArtifact) => {
            if (wsArtifact.session_id && wsArtifact.session_id !== getSid()) return;
            receivedSheetArtifact = wsArtifact;
            setArtifact({
              language: 'spreadsheet',
              artifactId: wsArtifact.artifact_id,
              title: wsArtifact.title,
              snapshot: wsArtifact.snapshot,
              sheetNames: wsArtifact.sheet_names ?? [],
              sheetCount: wsArtifact.sheet_count ?? 0,
              version: wsArtifact.version,
            });
          },
          onWebsiteArtifact: (wsArtifact) => {
            const activeSid = getSid();
            if (wsArtifact.session_id && wsArtifact.session_id !== activeSid) return;
            receivedWebsiteArtifact = wsArtifact;
            const nextArtifact: Artifact = {
              language: 'website',
              artifactId: wsArtifact.artifact_id,
              html: wsArtifact.preview_html,
              title: wsArtifact.title,
              projectSlug: wsArtifact.project_slug,
              stack: wsArtifact.stack,
              fileCount: wsArtifact.file_count,
            };
            setArtifact(nextArtifact);
            setSessions((prev) =>
              prev.map((session) =>
                session.id === activeSid
                  ? {
                      ...session,
                      updatedAt: Date.now(),
                      messages: session.messages.map((message) =>
                        message.id === assistantMessageId
                          ? {
                              ...message,
                              websiteArtifact: websiteMessageArtifact(wsArtifact),
                            }
                          : message,
                      ),
                    }
                  : session,
              ),
            );
          },
          onBudget: (budget) => {
            setRunStatus((prev) =>
              prev.step === budget.step && prev.maxSteps === budget.maxSteps
                ? prev
                : { ...prev, step: budget.step, maxSteps: budget.maxSteps },
            );
          },
          onDelta: (_, fullText) => {
            hasStreamedContent = true;
            hasAssistantActivity = true;
            setRunStatus((prev) =>
              prev.phase === 'generating_ppt' || prev.phase === 'rendering_ppt' || prev.phase === 'rendering_website'
                ? prev
                : { phase: 'streaming', label: '大模型正在输出' },
            );
            pendingDelta = { fullText, isPpt: chatMode === 'ppt' };
            scheduleStreamFlush();
          },
          onReasoningDelta: (_, fullReasoning) => {
            hasAssistantActivity = true;
            pendingReasoning = fullReasoning;
            scheduleStreamFlush();
          },
          onToolCalls: (toolCalls) => {
            hasAssistantActivity = true;
            flushStreamUpdates();
            const activeSid = getSid();
            setSessions((prev) =>
              prev.map((session) =>
                session.id === activeSid
                  ? {
                      ...session,
                      messages: session.messages.map((message) =>
                        message.id === assistantMessageId
                          ? {
                              ...message,
                              toolCalls,
                              blocks: syncToolBlocks(
                                message.blocks || [],
                                toolCalls,
                                message.toolCalls || [],
                              ),
                            }
                          : message,
                      ),
                    }
                  : session,
              ),
            );
          },
          onUserDecision: (decision: unknown) => {
            const d = normalizeDecision(decision);
            if (!d) return;
            const tagged: UserDecision = { ...d, session_id: getSid() ?? d.session_id };
            setPendingDecisions((prev) => {
              if (prev.some((item) => item.decision_id === tagged.decision_id)) return prev;
              return [...prev, tagged];
            });
          },
          onUserInputRequired: (input) => {
            const base = input as unknown as UserInputRequest;
            const tagged: UserInputRequest = {
              ...base,
              session_id: base.session_id || stateSessionIdForInput() || '',
            };
            onUserInputRequired?.(tagged);
          },
          onApiApprovalRequired: (approval) => {
            onApiApprovalRequired?.(approval as unknown as ApiApprovalRequest);
          },
        });

        flushStreamUpdates();

        const finalSidForStop = getSid();
        if (response.finishReason === 'length') {
          toast.warning('回复被截断：输出达到 token 上限，内容可能不完整。可以发送「继续」接续，或精简需求后重试。', {
            duration: 8000,
          });
        } else if (response.finishReason === 'interrupted') {
          // 用户主动点停止是预期行为，不弹「连接意外中断」误导；
          // 只有非用户触发的中断（网络断开等）才警告。
          const userStopped = finalSidForStop
            ? userStoppedSessionsRef.current.delete(finalSidForStop)
            : false;
          if (!userStopped) {
            toast.warning('连接意外中断，当前回复可能不完整，请刷新或重试。', { duration: 6000 });
          }
        }

        const pptArtifact = response.pptArtifact || receivedPptArtifact;
        const websiteArtifact = response.websiteArtifact || receivedWebsiteArtifact;
        const sheetArtifact = response.sheetArtifact || receivedSheetArtifact;
        const documentArtifact = response.documentArtifact || receivedDocumentArtifact;
        const finalSid = getSid();
        const prevSessionBeforeFinal = sessionsRef.current.find((s) => s.id === finalSid);
        const wasCompressedBefore = Boolean(prevSessionBeforeFinal?.contextCompressed);

        setSessions((prev) =>
          prev.map((session) =>
            session.id === finalSid
              ? {
                  ...session,
                  updatedAt: Date.now(),
                  messages: session.messages.map((message) =>
                    message.id === assistantMessageId
                      ? {
                          ...message,
                          text: response.text,
                          toolCalls: response.toolCalls,
                          blocks: syncToolBlocks(
                            syncTextBlocks(message.blocks || [], response.text, (message.text || '').length),
                            response.toolCalls || [],
                            message.toolCalls || [],
                          ),
                          pptArtifact: pptArtifact
                            ? {
                                status: 'ready',
                                artifactId: pptArtifact.artifact_id,
                                title: pptArtifact.title,
                                slideCount: pptArtifact.slide_count,
                                html: pptArtifact.html,
                                theme: pptArtifact.theme,
                              }
                            : undefined,
                          websiteArtifact: websiteArtifact
                            ? {
                                status: 'ready',
                                artifactId: websiteArtifact.artifact_id,
                                title: websiteArtifact.title,
                                projectSlug: websiteArtifact.project_slug,
                                stack: websiteArtifact.stack,
                                html: websiteArtifact.preview_html,
                              }
                            : undefined,
                          sheetArtifact: sheetArtifact
                            ? {
                                status: 'ready',
                                artifactId: sheetArtifact.artifact_id,
                                title: sheetArtifact.title,
                                sheetNames: sheetArtifact.sheet_names ?? [],
                                sheetCount: sheetArtifact.sheet_count ?? 0,
                              }
                            : undefined,
                          documentArtifact: documentArtifact
                            ? {
                                status: 'ready',
                                artifactId: documentArtifact.artifact_id,
                                title: documentArtifact.title,
                                charCount: documentArtifact.char_count ?? 0,
                              }
                            : undefined,
                        }
                      : message,
                  ),
                  summary: response.sessionState?.summary ?? session.summary,
                  contextCompressed:
                    response.sessionState?.context_compressed ?? session.contextCompressed,
                  storage: response.sessionState?.storage ?? session.storage,
                  lastUsage: response.sessionState?.last_usage ?? session.lastUsage,
                  latencyMs: response.sessionState?.last_latency_ms ?? session.latencyMs,
                  llmCalls: response.sessionState?.last_llm_calls ?? session.llmCalls,
                }
              : session,
          ),
        );

        if (!wasCompressedBefore && response.sessionState?.context_compressed) {
          useActivityNoticeStore.getState().push({
            kind: 'context_compressed',
            title: '上下文已压缩',
            detail: response.sessionState.summary?.split('\n').find((l) => l.trim()) || '更早的对话已总结为要点',
          });
        }

        const htmlMatch = /```html\n([\s\S]*?)\n```/.exec(response.text);
        const svgMatch = /```svg\n([\s\S]*?)\n```/.exec(response.text);
        if (documentArtifact)
          setArtifact({
            language: 'document',
            artifactId: documentArtifact.artifact_id,
            title: documentArtifact.title,
            snapshot: documentArtifact.snapshot,
            charCount: documentArtifact.char_count ?? 0,
            version: documentArtifact.version,
          });
        else if (sheetArtifact)
          setArtifact({
            language: 'spreadsheet',
            artifactId: sheetArtifact.artifact_id,
            title: sheetArtifact.title,
            snapshot: sheetArtifact.snapshot,
            sheetNames: sheetArtifact.sheet_names ?? [],
            sheetCount: sheetArtifact.sheet_count ?? 0,
            version: sheetArtifact.version,
          });
        else if (pptArtifact)
          setArtifact({
            language: 'ppt' as const,
            artifactId: pptArtifact.artifact_id,
            html: pptArtifact.html,
            title: pptArtifact.title,
            slideCount: pptArtifact.slide_count,
            theme: pptArtifact.theme,
          });
        else if (websiteArtifact)
          setArtifact({
            language: 'website',
            artifactId: websiteArtifact.artifact_id,
            html: websiteArtifact.preview_html,
            title: websiteArtifact.title,
            projectSlug: websiteArtifact.project_slug,
            stack: websiteArtifact.stack,
            fileCount: websiteArtifact.file_count,
          });
        else if (htmlMatch) setArtifact({ code: htmlMatch[1], language: 'html' });
        else if (svgMatch) setArtifact({ code: svgMatch[1], language: 'svg' });

        setRunStatus(
          response.finishReason === 'interrupted'
            ? { phase: 'error', label: '连接意外中断' }
            : { phase: 'done', label: '本轮回复已完成' },
        );
        if (finalSid && finalSid !== useChatStore.getState().currentSessionId) {
          useActivityNoticeStore.getState().push({
            kind: response.finishReason === 'interrupted' ? 'run_error' : 'run_done',
            title: response.finishReason === 'interrupted' ? '后台回复中断' : '后台回复已完成',
            detail: response.text.slice(0, 60) || undefined,
          });
        }

        if (history.length === 0 || (history.length + 2) % 4 === 0) {
          generateTitle([
            ...history,
            userMessage,
            {
              id: assistantMessageId,
              role: 'model',
              text: response.text,
              toolCalls: response.toolCalls,
            },
          ])
            .then((title) => {
              const sid = getSid();
              setSessions((prev) =>
                prev.map((s) => (s.id === sid ? { ...s, title } : s)),
              );
            })
            .catch((err) => {
              // 标题生成失败不影响主流程，仅记录
              console.warn('Generate title failed:', err);
            });
        }
        return true;
      } catch (err) {
        const activeSid = getSid();
        if (
          abortController.signal.aborted ||
          (err instanceof DOMException && err.name === 'AbortError')
        ) {
          if (activeSid && assistantMessageId) {
            setSessions((prev) =>
              prev.map((session) =>
                session.id === activeSid
                  ? {
                      ...session,
                      updatedAt: Date.now(),
                      messages: session.messages.map((message) =>
                        message.id === assistantMessageId
                          ? {
                              ...message,
                              text: message.text.trim()
                                ? `${message.text.trimEnd()}\n\n已停止请求。`
                                : '已停止请求。',
                            }
                          : message,
                      ),
                    }
                  : session,
              ),
            );

            // 中断时保留已有的 artifact（PPT / Website）
            const currentSession = sessionsRef.current.find(s => s.id === activeSid);
            const currentMessage = currentSession?.messages.find(m => m.id === assistantMessageId);
            if (currentMessage?.pptArtifact?.status === 'ready' && currentMessage.pptArtifact.html) {
              setArtifact({
                language: 'ppt',
                artifactId: currentMessage.pptArtifact.artifactId,
                html: currentMessage.pptArtifact.html,
                title: currentMessage.pptArtifact.title || '',
                slideCount: currentMessage.pptArtifact.slideCount || 0,
                theme: currentMessage.pptArtifact.theme,
              });
            } else if (currentMessage?.websiteArtifact?.status === 'ready' && currentMessage.websiteArtifact.html) {
              setArtifact({
                language: 'website',
                artifactId: currentMessage.websiteArtifact.artifactId || '',
                html: currentMessage.websiteArtifact.html,
                title: currentMessage.websiteArtifact.title || '',
                projectSlug: currentMessage.websiteArtifact.projectSlug || '',
              });
            }
          }
          setRunStatus({ phase: 'done', label: '已停止请求' });
          return true; // 用户主动停止：消息已入列，附件可清理
        }
        console.error('Send error:', err);
        if (activeSid && assistantMessageId) {
          setSessions((prev) =>
            prev.map((session) =>
              session.id === activeSid
                ? {
                    ...session,
                    messages: session.messages.filter(
                      (message) =>
                        hasStreamedContent || hasAssistantActivity || message.id !== assistantMessageId,
                    ),
                  }
                : session,
            ),
          );
        }
        const errMsg = err instanceof Error ? err.message : '发送消息失败，请检查后端服务或网络连接。';
        setError(errMsg);
        setRunStatus({ phase: 'error', label: '本轮回复失败' });
        if (activeSid && activeSid !== useChatStore.getState().currentSessionId) {
          useActivityNoticeStore.getState().push({
            kind: 'run_error',
            title: '后台对话出错',
            detail: errMsg,
          });
        }
        return false; // 失败：让调用方保留用户输入（如未上传成功的附件）
      } finally {
        flushStreamUpdates();
        const activeSid = getSid();
        const removedKeys: string[] = [];
        for (const [key, ctrl] of abortControllersRef.current) {
          if (ctrl === abortController) {
            abortControllersRef.current.delete(key);
            removedKeys.push(key);
          }
        }
        const hasOtherStream = (sessionId: string): boolean =>
          [...abortControllersRef.current.entries()].some(
            ([key, ctrl]) => key === sessionId && !ctrl.signal.aborted,
          );

        const active = activeStreamSessionIdsRef.current;
        let activeChanged = false;
        for (const key of removedKeys) {
          if (!hasOtherStream(key) && active.has(key)) {
            active.delete(key);
            activeChanged = true;
          }
        }
        if (activeChanged) setActiveStreamIds(new Set(active));

        setLoadingSessionId((prev) => {
          if (prev !== activeSid && prev !== null) return prev;
          if (prev !== null && hasOtherStream(prev)) return prev; // 新流接管了 loading
          return null;
        });
        if (activeSid && !hasOtherStream(activeSid)) clearDecisionsForSession(activeSid);
      }
    },
    [
      // sessions 经 sessionsRef 读取（流式期间每帧 setSessions，依赖会导致本回调每帧换引用）
      currentSessionId,
      currentSession,
      chatMode,
      // visual_style 在回调里直接读取，必须以依赖纳入闭包（无 ref 同步）。
      visualStyle,
      approvalMode,
      selectedAgentProfileId,
      selectedAgent,
      isLoading,
      setSessions,
      setCurrentSessionId,
      applySessionState,
      setArtifact,
      setInputValue,
      setError,
      setPendingDecisions,
      setRunStatus,
      onUserInputRequired,
      onApiApprovalRequired,
      loadingSessionId,
      setActiveStreamIds,
      syncActiveStreams,
      clearDecisionsForSession,
    ],
  );

  // 供排队 effect 调用（effect 不能直接依赖 handleSend：它是每轮重建的 callback，
  // 依赖它会让 effect 在流式期间反复触发）
  useEffect(() => {
    handleSendRef.current = handleSend;
  }, [handleSend]);

  const handleDecisionMade = useCallback(
    async (decisionId: string, answer: string): Promise<boolean> => {
      let removedDecision: UserDecision | undefined;
      setPendingDecisions((prev) => {
        removedDecision = prev.find((d) => d.decision_id === decisionId);
        return prev.filter((d) => d.decision_id !== decisionId);
      });
      try {
        await submitUserDecision(decisionId, answer);
        return true;
      } catch (err) {
        console.error('Decision submit error:', err);
        if (removedDecision) {
          setPendingDecisions((prev) =>
            prev.some((d) => d.decision_id === decisionId) ? prev : [...prev, removedDecision as UserDecision],
          );
        }
        setError('决策提交失败，请重试或检查后端服务。');
        return false;
      }
    },
    [setError, setPendingDecisions],
  );

  return {
    isLoading,
    error,
    setError,
    runStatus,
    setRunStatus,
    abortControllersRef,
    pendingDecisions,
    handleSend,
    handleStopGeneration,
    handleApprovalDecision,
    handleDecisionMade,
    /** 正在流式运行的会话集合（侧栏呼吸点等环境感知 UI 消费） */
    activeStreamIds,
  };
}
