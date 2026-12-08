import { useState, useEffect, useRef, useCallback } from 'react';
import { Session, Message } from '../types';
import { listSessions, deleteSession as deleteSessionApi, getSessionMessages, getSessionMessagesPage, getSessionArtifacts } from '../services/agentService';
import { getStoredUser } from '../services/authService';
import { useChatStore } from '../stores/chatStore';
import {
  MAX_SESSIONS,
  convertBackendSession,
  mergeLocalIntoConverted,
  reconcileBackendWithLocal,
} from '../lib/sessionMerge';
import {
  patchLastModelMessage,
  pptMessageArtifact,
  sheetMessageArtifact,
  websiteMessageArtifact,
} from '../lib/artifactSnapshots';

const MAX_PERSISTED_MESSAGES_PER_SESSION = 120;
const MAX_PERSISTED_TEXT_LENGTH = 30_000;
const MAX_PERSISTED_TOOL_RESULT_LENGTH = 10_000;

// 按用户 ID 隔离缓存 key
function getCacheKey(): string {
  const user = getStoredUser();
  return user ? `chat_sessions_${user.id}` : 'chat_sessions_guest';
}

/** 上次打开的会话 id：刷新后恢复到原会话（含 PPT/网站预览面板） */
const CURRENT_SESSION_KEY = 'chat_current_session_id';

function loadCachedCurrentSessionId(): string | null {
  try {
    return localStorage.getItem(CURRENT_SESSION_KEY);
  } catch {
    return null;
  }
}

function clampText(value: string | undefined, limit: number): string | undefined {
  if (!value) return value;
  return value.length > limit ? `${value.slice(0, limit)}...` : value;
}

function compactMessageForStorage(message: Message): Message {
  return {
    ...message,
    text: clampText(message.text, MAX_PERSISTED_TEXT_LENGTH) || '',
    reasoningText: clampText(message.reasoningText, MAX_PERSISTED_TEXT_LENGTH),
    // blob URL 无法跨刷新恢复；保留元数据供 UI 提示「附件需重新上传」
    attachments: message.attachments?.map((att) => ({
      name: att.name,
      type: att.type,
      url: '',
    })),
    toolCalls: message.toolCalls?.map((tool) => ({
      ...tool,
      result: clampText(tool.result, MAX_PERSISTED_TOOL_RESULT_LENGTH),
    })),
    // 缓存瘦身：剥离 artifact HTML（单份最大可达 500KB），只保留元数据。
    // 预览恢复走回源：loadSessionMessages → getSessionArtifacts（Chat.tsx 会话切换时触发）。
    pptArtifact: message.pptArtifact
      ? {
          status: message.pptArtifact.status,
          artifactId: message.pptArtifact.artifactId,
          title: message.pptArtifact.title,
          slideCount: message.pptArtifact.slideCount,
          html: undefined,
          theme: message.pptArtifact.theme,
        }
      : undefined,
    websiteArtifact: message.websiteArtifact
      ? {
          status: message.websiteArtifact.status,
          artifactId: message.websiteArtifact.artifactId,
          title: message.websiteArtifact.title,
          projectSlug: message.websiteArtifact.projectSlug,
          html: undefined,
        }
      : undefined,
  };
}

function loadCachedSessions(): Session[] {
  const key = getCacheKey();
  const saved = localStorage.getItem(key);
  if (!saved) return [];
  try {
    const parsed = JSON.parse(saved);
    return Array.isArray(parsed) ? parsed as Session[] : [];
  } catch {
    return [];
  }
}

/**
 * 本地新建会话 ID 形如 `${Date.now()}-${随机后缀}`（见 useChatStream.handleSend），
 * 后端真实 session_id 是 UUID / 服务端生成的字符串，不会是这种格式。
 */
export function isLocalPendingSessionId(id: string): boolean {
  return /^\d{10,}-[a-z0-9]+$/i.test(id);
}

function saveSessionsToCache(sessions: Session[]) {
  const key = getCacheKey();
  // 过滤掉空会话（没有消息的会话，除了当前正在创建的），并限制总数为 24
  const nonEmptySessions = sessions.filter(s => s.messages.length > 0).slice(0, MAX_SESSIONS);
  const compacted = nonEmptySessions.map((session) => ({
    ...session,
    messages: session.messages
      .slice(-MAX_PERSISTED_MESSAGES_PER_SESSION)
      .map((message) => compactMessageForStorage(message)),
  }));
  try {
    localStorage.setItem(key, JSON.stringify(compacted));
  } catch (e) {
    // QuotaExceededError: 配额超限，逐个会话缩减直到能存下
    if (e instanceof DOMException && e.name === 'QuotaExceededError') {
      console.warn('localStorage quota exceeded, reducing cache size');
      try {
        // 只保留最近 5 个会话，每个最多 20 条消息
        const minimal = compacted.slice(0, 5).map(s => ({
          ...s,
          messages: s.messages.slice(-20),
        }));
        localStorage.setItem(key, JSON.stringify(minimal));
      } catch {
        // 仍然超限，清空缓存
        try { localStorage.removeItem(key); } catch { /* ignore */ }
      }
    }
  }
}

export function useChatSessions() {
  // 会话数据状态已迁入 zustand chatStore（R3-2）：store 提供 React dispatch
  // 同形状的 setter，本 hook 的全部内部逻辑（合并/回源/持久化）不变。
  // 挂载时把 localStorage 缓存播种进 store（store 初始为空，避免模块级循环导入）。
  const sessions = useChatStore((s) => s.sessions);
  const setSessions = useChatStore((s) => s.setSessions);
  const currentSessionId = useChatStore((s) => s.currentSessionId);
  const setCurrentSessionId = useChatStore((s) => s.setCurrentSessionId);
  const visibleSessionsCount = useChatStore((s) => s.visibleSessionsCount);
  const setVisibleSessionsCount = useChatStore((s) => s.setVisibleSessionsCount);
  const [isLoading, setIsLoading] = useState(true);
  const hydratedRef = useRef(false);

  useEffect(() => {
    if (hydratedRef.current) return;
    hydratedRef.current = true;
    // 仅在 store 为空时播种（路由来回切换时 store 已有数据，不覆盖）
    if (useChatStore.getState().sessions.length === 0) {
      const cached = loadCachedSessions();
      if (cached.length > 0) setSessions(cached);
      if (useChatStore.getState().currentSessionId === null) {
        setCurrentSessionId(loadCachedCurrentSessionId());
      }
    }
  }, [setSessions, setCurrentSessionId]);

  const persistTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const currentSession = sessions.find(s => s.id === currentSessionId);

  const visibleSessions = sessions.slice(0, visibleSessionsCount);
  const hasMoreSessions = sessions.length > visibleSessionsCount;

  // 持久化当前会话 id，刷新后回到同一会话（否则刷新即回到空态，
  // 用户会以为 PPT/网站产物丢了）
  useEffect(() => {
    try {
      if (currentSessionId) {
        localStorage.setItem(CURRENT_SESSION_KEY, currentSessionId);
      } else {
        localStorage.removeItem(CURRENT_SESSION_KEY);
      }
    } catch {
      /* 隐私模式/配额限制：忽略 */
    }
  }, [currentSessionId]);

  // Load sessions from backend on mount
  useEffect(() => {
    let cancelled = false;

    async function loadFromBackend() {
      try {
        const backendSessions = await listSessions();
        if (cancelled) return;

        // Convert backend sessions to frontend Session format
        const converted: Session[] = backendSessions.map(convertBackendSession);

        // Merge with cached sessions (preserve messages from cache)
        const cachedSessions = loadCachedSessions();
        const merged = mergeLocalIntoConverted(converted, cachedSessions, { keepMessagesOnly: true });

        // Use functional update to preserve sessions created in-flight
        // (e.g. from home page navigation) that haven't reached the backend yet
        setSessions((prev) => {
          // 持久化交给下方 [sessions] 防抖 effect 统一处理（不在 setState updater 内做副作用）
          return reconcileBackendWithLocal(mergeLocalIntoConverted(merged, prev), prev);
        });

        // 缓存的当前会话可能已被删除（另一标签页/后端清理），此时退回空态。
        // 但不能误伤**本轮在前端新建、还没落到后端的会话**（home 页跳转 /
        // 刚发出第一条消息）：它们不在 merged（后端快照）里，却真实存在于
        // prev（内存中的最新列表）。本地 ID 形如 `${Date.now()}-${随机后缀}`。
        setCurrentSessionId((prevId) => {
          if (!prevId) return null;
          if (merged.some((s) => s.id === prevId)) return prevId;
          // 本轮在前端新建、还没落到后端的会话（in-flight）——保留。
          // 真实后端 session_id 不是时间戳格式，本地新建 ID 都是时间戳前缀。
          if (isLocalPendingSessionId(prevId)) return prevId;
          return null;
        });
      } catch (error) {
        console.error('Failed to load sessions from backend:', error);
        // Keep cached sessions on error
      } finally {
        if (!cancelled) {
          setIsLoading(false);
        }
      }
    }

    loadFromBackend();

    return () => {
      cancelled = true;
    };
  }, []);

  // Persist to localStorage asynchronously during idle frames to avoid main-thread jank
  useEffect(() => {
    if (persistTimerRef.current) clearTimeout(persistTimerRef.current);
    let idleHandle: number | null = null;
    persistTimerRef.current = setTimeout(() => {
      const w = window as Window & {
        requestIdleCallback?: (cb: () => void, opts?: { timeout: number }) => number;
        cancelIdleCallback?: (id: number) => void;
      };
      if (typeof w.requestIdleCallback === 'function') {
        idleHandle = w.requestIdleCallback(() => saveSessionsToCache(sessions), { timeout: 2000 });
      } else {
        saveSessionsToCache(sessions);
      }
    }, 800);
    return () => {
      if (persistTimerRef.current) clearTimeout(persistTimerRef.current);
      const w = window as Window & { cancelIdleCallback?: (id: number) => void };
      if (idleHandle !== null && typeof w.cancelIdleCallback === 'function') {
        w.cancelIdleCallback(idleHandle);
      }
    };
  }, [sessions]);

  // 跨标签页登录态同步：另一个标签页登出或切换账号时立即重置本页会话缓存
  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key === 'auth_token' || e.key === 'auth_user') {
        if (!e.newValue || e.oldValue !== e.newValue) {
          useChatStore.getState().reset();
        }
      }
    };
    window.addEventListener('storage', onStorage);
    return () => window.removeEventListener('storage', onStorage);
  }, []);

  const loadMoreSessions = useCallback(() => {
    setVisibleSessionsCount(prev => prev + 10);
  }, []);

  const createNewChat = useCallback(() => {
    setCurrentSessionId(null);
  }, []);

  /**
   * 可靠删除：先乐观移除本地，调用后端 DELETE；失败时仅恢复被删条目（不覆盖后续操作）。
   * 返回 true=成功，false=失败（已回滚）。
   */
  const deleteSession = useCallback(async (id: string): Promise<boolean> => {
    const prevList = useChatStore.getState().sessions;
    const deletedIndex = prevList.findIndex((s) => s.id === id);
    const deletedItem = deletedIndex >= 0 ? prevList[deletedIndex] : undefined;
    const wasCurrent = useChatStore.getState().currentSessionId === id;
    setSessions(prev => prev.filter(s => s.id !== id));
    setCurrentSessionId(prev => (prev === id ? null : prev));

    try {
      await deleteSessionApi(id);
      return true;
    } catch (error) {
      console.error('Failed to delete session from backend:', error);
      if (deletedItem) {
        setSessions((prev) => {
          if (prev.some((s) => s.id === id)) return prev;
          const next = [...prev];
          next.splice(Math.min(Math.max(deletedIndex, 0), next.length), 0, deletedItem);
          return next;
        });
      }
      if (wasCurrent) setCurrentSessionId(id);
      return false;
    }
  }, [setSessions, setCurrentSessionId]);

  const applySessionState = useCallback((targetId: string, state: {
    session_id: string;
    summary?: string | null;
    context_compressed?: boolean;
    storage?: string;
    last_usage?: Record<string, number> | null;
    last_latency_ms?: number | null;
    last_llm_calls?: number | null;
  }) => {
    setSessions(prev => prev.map(session => (
      session.id === targetId || session.id === state.session_id
        ? {
            ...session,
            id: state.session_id || session.id,
            summary: state.summary ?? session.summary,
            contextCompressed: state.context_compressed ?? session.contextCompressed,
            storage: state.storage ?? session.storage,
            lastUsage: state.last_usage ?? session.lastUsage,
            latencyMs: state.last_latency_ms ?? session.latencyMs,
            llmCalls: state.last_llm_calls ?? session.llmCalls,
          }
        : session
    )));
    if (targetId !== state.session_id && state.session_id) {
      setCurrentSessionId(prev => (prev === targetId ? state.session_id : prev));
    }
  }, []);

  const updateSessionMessage = useCallback((sessionId: string, messageId: string, updater: (msg: Message) => Message) => {
    setSessions(prev => prev.map(s => (
      s.id === sessionId
        ? { ...s, updatedAt: Date.now(), messages: s.messages.map(m => m.id === messageId ? updater(m) : m) }
        : s
    )));
  }, []);

  const addMessagesToSession = useCallback((sessionId: string, messages: Message[]) => {
    setSessions(prev => prev.map(s => (
      s.id === sessionId
        ? { ...s, updatedAt: Date.now(), messages: [...s.messages, ...messages] }
        : s
    )));
  }, []);

  const createSession = useCallback((session: Session) => {
    setSessions(prev => [session, ...prev].slice(0, MAX_SESSIONS));
  }, []);

  const refreshSessions = useCallback(async () => {
    try {
      const backendSessions = await listSessions();
      const converted: Session[] = backendSessions.map(convertBackendSession);

      setSessions((prev) => {
        // 持久化交给 [sessions] 防抖 effect 统一处理（不在 setState updater 内做副作用）
        return reconcileBackendWithLocal(
          mergeLocalIntoConverted(converted, prev, { keepMessagesOnly: true }),
          prev,
        );
      });
    } catch (error) {
      console.error('Failed to refresh sessions:', error);
    }
  }, [setSessions]);

  /** 按会话记录最近一次 loadSessionMessages 序列号，防快速切换回源覆盖 */
  const loadSeqRef = useRef<Record<string, number>>({});

  /** 从后端加载指定会话的完整消息历史（用于刷新后恢复） */
  const loadSessionMessages = useCallback(async (sessionId: string): Promise<boolean> => {
    const seq = (loadSeqRef.current[sessionId] ?? 0) + 1;
    loadSeqRef.current[sessionId] = seq;
    try {
      const [rawMessages, artifactsResp] = await Promise.all([
        getSessionMessages(sessionId),
        getSessionArtifacts(sessionId).catch(err => {
          // 404 = 新建对话的本地会话还没落库（与 messages 同一竞态），静默
          if ((err as { status?: number })?.status !== 404) {
            console.warn('Failed to load session artifacts:', err);
          }
          return null;
        }),
      ]);
      if (loadSeqRef.current[sessionId] !== seq) return false;
      // 若该会话当前正有活跃 SSE 流在运行，禁止用历史快照覆盖内存中正在流式生长的消息
      if (useChatStore.getState().activeStreamIds.has(sessionId)) return true;

      let messages: Message[] = [...rawMessages];      // 产物可能存在但消息里没有可挂载的 model 消息（如生成被中断、
      // 或助手消息未落库）。此时构造一条占位消息承载产物，否则产物会被
      // 静默丢弃，用户表现为"生成过的网站打不开预览"。
      const hasArtifact = Boolean(
        artifactsResp?.ppt_artifact ||
          artifactsResp?.website_artifact ||
          artifactsResp?.sheet_artifact ||
          // 漏了 document：会导致只有文档的会话被判为「无产物」，
          // messages 里也不挂 documentArtifact —— 侧栏产物库看不到文档，
          // 点开文档 tab 拿到的是空快照（编辑器空白、字数 0）。
          artifactsResp?.document_artifact,
      );
      if (messages.length === 0) {
        if (!hasArtifact) return false;
        messages.push({
          id: `${sessionId}-artifact`,
          role: 'model',
          text: '',
        });
      }

      // 表格产物：快照不入缓存，这里只记引用，刷新后由 Chat.tsx 重新拉快照。
      // 三类挂载统一走 artifactSnapshots（与 useChatStream 共享同一份映射）。
      let mounted = [...messages];

      // 文档产物：与表格同构 —— 快照体量大不入缓存，这里把真实引用挂到
      // 最后一条 model 消息上，侧栏/产物库/编辑器都从它取数据。
      // （此前完全漏了 document_artifact：只有文档的会话被判为"无产物"，
      //   侧栏看不到文档、文档 tab 拿到空快照 → 编辑器空白、字数 0。）
      const docArt = artifactsResp?.document_artifact;
      if (docArt) {
        mounted = patchLastModelMessage(mounted, (message) => ({
          ...message,
          documentArtifact: {
            status: 'ready',
            artifactId: docArt.artifact_id,
            title: docArt.title,
            charCount: docArt.char_count ?? 0,
          },
        }));
      }

      const sheetArt = artifactsResp?.sheet_artifact;
      if (sheetArt) {
        mounted = patchLastModelMessage(mounted, (message) => ({
          ...message,
          sheetArtifact: sheetMessageArtifact(sheetArt),
        }));
      }

      // 把最新 artifact 挂到最后一条 model 消息上
      const pptArt = artifactsResp?.ppt_artifact;
      if (pptArt) {
        mounted = patchLastModelMessage(mounted, (message) => ({
          ...message,
          pptArtifact: pptMessageArtifact(pptArt),
        }));
      }

      // website 制品同样回源补全（缓存剥离 HTML 后依赖此路径恢复预览）；
      // 这里的 preview_url 是回源时新签的令牌，可以落快照
      const wsArt = artifactsResp?.website_artifact;
      if (wsArt) {
        mounted = patchLastModelMessage(mounted, (message) => ({
          ...message,
          websiteArtifact: websiteMessageArtifact(wsArt, { previewUrl: wsArt.preview_url }),
        }));
      }
      messages = mounted;

      setSessions(prev => prev.map(s =>
        s.id === sessionId
          ? { ...s, messages, updatedAt: Date.now() }
          : s
      ));
      return true;
    } catch (error) {
      // 404「会话不存在」= 新建对话的本地会话还没落库（回源跑赢了流式请求），
      // 属于正常时序竞态：本地已持有完整消息，静默返回即可，不刷报错。
      const status = (error as { status?: number })?.status;
      if (status === 404) {
        return false;
      }
      console.error('Failed to load session messages:', error);
      return false;
    }
  }, [setSessions]);

  /** 每个会话的分页游标状态（上滑加载更早消息用） */
  const earlierCursorRef = useRef<Record<string, { cursor: number | null; hasMore: boolean; loading: boolean }>>({});

  /** 该会话是否还有更早的历史可加载 */
  const hasEarlierMessages = useCallback(
    (sessionId: string): boolean => earlierCursorRef.current[sessionId]?.hasMore ?? false,
    [],
  );

  /** 上滑加载更早的一页消息，前插到会话头部。
   *
   * 首次调用从「最新一页」之外开始（cursor 为 null 表示还没翻过，此时先取
   * 最新一页作为基准再往前翻；若会话很短则直接返回 hasMore=false）。
   * 并发保护：同一会话的加载在途时直接忽略重复触发。
   */
  const loadEarlierMessages = useCallback(async (sessionId: string): Promise<number> => {
    const state = earlierCursorRef.current[sessionId];
    if (state?.loading) return 0;
    if (state && !state.hasMore) return 0;

    earlierCursorRef.current[sessionId] = { cursor: state?.cursor ?? null, hasMore: true, loading: true };
    try {
      // 游标语义：null = 取最新一页；有值 = 取比它更早的一页。
      // 后端返回的 next_cursor 就是本页最早一条的 row_id，直接作为下次游标。
      const page = await getSessionMessagesPage(sessionId, { beforeId: state?.cursor ?? null, limit: 50 });
      earlierCursorRef.current[sessionId] = {
        cursor: page.nextCursor,
        hasMore: page.hasMore,
        loading: false,
      };
      if (page.messages.length === 0) return 0;

      // 前插并去重（按 id），避免与内存里已有消息重复
      setSessions((prev) =>
        prev.map((s) => {
          if (s.id !== sessionId) return s;
          const existingIds = new Set(s.messages.map((m) => m.id));
          const fresh = page.messages.filter((m) => !existingIds.has(m.id));
          if (fresh.length === 0) return s;
          return { ...s, messages: [...fresh, ...s.messages] };
        }),
      );
      return page.messages.length;
    } catch (error) {
      earlierCursorRef.current[sessionId] = {
        cursor: state?.cursor ?? null,
        hasMore: state?.hasMore ?? false,
        loading: false,
      };
      console.error('Failed to load earlier messages:', error);
      return 0;
    }
  }, [setSessions]);

  return {
    sessions,
    setSessions,
    currentSessionId,
    setCurrentSessionId,
    currentSession,
    visibleSessions,
    hasMoreSessions,
    loadMoreSessions,
    createNewChat,
    deleteSession,
    applySessionState,
    updateSessionMessage,
    addMessagesToSession,
    createSession,
    isLoading,
    refreshSessions,
    loadSessionMessages,
    loadEarlierMessages,
    hasEarlierMessages,
  };
}
