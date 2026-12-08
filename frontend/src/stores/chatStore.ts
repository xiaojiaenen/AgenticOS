/**
 * Chat UI 状态管理 — Zustand Store
 *
 * 纯 UI 状态 + 会话数据统一存放。此前会话数据（sessions / runStatus /
 * pendingDecisions 等）分散在 useChatSessions / useChatStream 的 useState 里，
 * 经一个 41 字段的 ChatContext 下发 —— 流式期间每帧重建 context。
 * 统一进 store 后组件按 selector 精准订阅。
 *
 * 关键契约：``setSessions`` 等 setter 保持 React ``Dispatch<SetStateAction<T>>``
 * 形状（接受值或 ``prev => next`` 函数），useChatSessions / useChatStream 的
 * 内部逻辑与签名因此无需改动。
 */
import { create } from 'zustand';
import type { Dispatch, SetStateAction } from 'react';
import type { Artifact, Session } from '../types';
import type { AgentProfile } from '../services/agentProfileService';
import type { SessionPanelId } from '../components/panel/types';
import type { WorkspaceEntry } from '../lib/workspaceArtifacts';

export type ChatMode = 'general' | 'ppt' | 'website' | 'email' | 'bigdata' | 'office';

export type ChatRunStatus = {
  phase: 'idle' | 'thinking' | 'streaming' | 'generating_ppt' | 'rendering_ppt' | 'rendering_website' | 'done' | 'error';
  label: string;
  /** 运行预算：当前步 / 上限步（后端透出，用于"第 N/M 步"提示） */
  step?: number;
  maxSteps?: number;
};

/** React dispatch 形状的 setter：接受新值或 ``prev => next`` 函数。 */
type StateDispatch<T> = Dispatch<SetStateAction<T>>;

function applyAction<T>(current: T, action: SetStateAction<T>): T {
  return typeof action === 'function' ? (action as (prev: T) => T)(current) : action;
}

interface ChatUIState {
  /** 退出登录 / 切换账号时清空用户态数据，防止串号。 */
  reset: () => void;

  // ── 输入 ──
  inputValue: string;
  setInputValue: (v: string) => void;

  // ── 会话数据（原 useChatSessions 的 useState）──
  sessions: Session[];
  setSessions: StateDispatch<Session[]>;
  currentSessionId: string | null;
  setCurrentSessionId: StateDispatch<string | null>;
  /** 会话列表分页：一次多显示几个 */
  visibleSessionsCount: number;
  setVisibleSessionsCount: StateDispatch<number>;

  // ── 流式状态（原 useChatStream 的 useState）──
  runStatus: ChatRunStatus;
  setRunStatus: StateDispatch<ChatRunStatus>;
  pendingDecisions: import('../components/chat/DecisionPanel').UserDecision[];
  setPendingDecisions: StateDispatch<import('../components/chat/DecisionPanel').UserDecision[]>;
  /** 流式错误（与 UI 状态无冲突，沿旧名） */
  streamError: string | null;
  setStreamError: StateDispatch<string | null>;

  // ── 模式 ──
  chatMode: ChatMode;
  setChatMode: (mode: ChatMode) => void;
  /**
   * PPT 视觉风格（与配色主题正交）。
   *
   * 主题在生成后还能通过 retheme 切换（只换色值）；风格写进了 SVG 的
   * 形状/留白/纹理，生成后无法改 —— 所以这里是「下次生成用哪个风格」。
   * 空字符串 = 不指定，由模型从 18 种目录里自行选择。
   */
  visualStyle: string;
  setVisualStyle: (style: string) => void;
  /** 会话级审批模式：ask 逐次确认 / auto 只读自动放行 / full 全放行 */
  approvalMode: 'ask' | 'auto' | 'full';
  setApprovalMode: (mode: 'ask' | 'auto' | 'full') => void;

  // ── 智能体 ──
  agentProfiles: AgentProfile[];
  setAgentProfiles: (profiles: AgentProfile[]) => void;
  selectedAgentProfileId: number | null;
  setSelectedAgentProfileId: (id: number | null) => void;

  // ── 侧边栏 ──
  isSidebarOpen: boolean;
  setIsSidebarOpen: (open: boolean) => void;
  isSidebarHiddenByArtifact: boolean;
  setIsSidebarHiddenByArtifact: (hidden: boolean) => void;

  // ── 响应式 ──
  isMobile: boolean;
  setIsMobile: (mobile: boolean) => void;

  /**
   * 正在流式运行的会话 id 集合（可多个：切走会话不掐断后台流）。
   *
   * 供侧栏「运行中」呼吸点、浏览器标题等**环境感知**界面消费 ——
   * 数据源在 useChatStream（它管 AbortController 生命周期），这里只做
   * 共享投影。必须整体替换（new Set），zustand 浅比较不认 Set 的变更。
   */
  activeStreamIds: Set<string>;
  setActiveStreamIds: (ids: Set<string>) => void;

  // ── 制品面板 ──
  artifact: Artifact | null;
  setArtifact: (artifact: Artifact | null) => void;
  /**
   * 会话级面板（运行日志 / 会话文件）：不属于某个具体产物，没有产物时
   * 也要能打开。与 artifact 互斥 —— 互斥在 Chat.tsx 的传参层保证
   * （sessionPanel 打开时给产物区传 null）。
   */
  sessionPanel: SessionPanelId | null;
  setSessionPanel: (panel: SessionPanelId | null) => void;

  /**
   * 当前会话工作区里的可展示产物（html/csv/xlsx/图片…）。
   *
   * 由 useSessionWorkspaceOutputs 在会话切换 / run done 后拉一次，
   * 供消息 footer 的产物计数、侧栏产物库、侧栏 tab 共用，避免每条消息
   * 各自发请求。切换会话时立即清空，防止把上个会话的产物显示到新会话。
   */
  sessionWorkspaceOutputs: WorkspaceEntry[];
  setSessionWorkspaceOutputs: (entries: WorkspaceEntry[]) => void;

  // ── IDE 式侧栏标签 ──
  /** 侧栏是否展开（与「有没有标签」解耦：空侧栏也能展开显示可打开列表） */
  sidebarOpen: boolean;
  setSidebarOpen: (open: boolean) => void;
  /**
   * 侧栏宽度（px，桌面端）。可拖拽调整，存 localStorage。
   *
   * 为什么需要它：固定 420px 时 PPT 面板的 5 个按钮（主题/风格/导出/
   * 公开/演示）挤到文字竖排；而换行会让按钮跑出可视区。让用户自己拖
   * 最省事 —— 宽屏可以拖到 640 看完整工具栏，窄屏可以缩到 360 保对话区。
   */
  sidebarWidth: number;
  setSidebarWidth: (width: number) => void;
  /** 当前打开的侧栏标签（点产物/文件即入栈，按会话隔离由调用方保证） */
  sidebarTabs: import('../components/panel/IdeSidebar').SidebarTab[];
  activeSidebarTabId: string | null;
  /** 打开：已存在则激活，不存在则追加并激活 */
  openSidebarTab: (tab: import('../components/panel/IdeSidebar').SidebarTab) => void;
  closeSidebarTab: (id: string) => void;
  setActiveSidebarTab: (id: string) => void;
  /** 收起整条侧栏（清空标签） */
  closeSidebar: () => void;

  // ── 组合 action ──
  createNewChat: () => void;
}

export const useChatStore = create<ChatUIState>((set) => ({
  // 退出登录/切换账号时清空用户态数据。UI 偏好（侧栏宽度、模式等）保留。
  reset: () =>
    set({
      sessions: [],
      currentSessionId: null,
      visibleSessionsCount: 10,
      runStatus: { phase: 'idle', label: '已就绪' },
      pendingDecisions: [],
      streamError: null,
      artifact: null,
      sessionPanel: null,
      sessionWorkspaceOutputs: [],
      activeStreamIds: new Set<string>(),
      sidebarTabs: [],
      activeSidebarTabId: null,
      inputValue: '',
      agentProfiles: [],
      selectedAgentProfileId: null,
    }),

  inputValue: '',
  setInputValue: (v) => set({ inputValue: v }),

  // 会话数据：初始值沿用 localStorage 缓存（与原 useState 惰性初始化等价，
  // store 在模块导入期创建，同步读 localStorage 无副作用）
  sessions: [],
  setSessions: (action) => set((s) => ({ sessions: applyAction(s.sessions, action) })),
  currentSessionId: null,
  setCurrentSessionId: (action) =>
    set((s) => ({ currentSessionId: applyAction(s.currentSessionId, action) })),
  visibleSessionsCount: 10,
  setVisibleSessionsCount: (action) =>
    set((s) => ({ visibleSessionsCount: applyAction(s.visibleSessionsCount, action) })),

  runStatus: { phase: 'idle', label: '已就绪' },
  setRunStatus: (action) => set((s) => ({ runStatus: applyAction(s.runStatus, action) })),
  pendingDecisions: [],
  setPendingDecisions: (action) =>
    set((s) => ({ pendingDecisions: applyAction(s.pendingDecisions, action) })),
  streamError: null,
  setStreamError: (action) => set((s) => ({ streamError: applyAction(s.streamError, action) })),

  chatMode: 'general',
  setChatMode: (mode) => set({ chatMode: mode }),
  visualStyle: '',
  setVisualStyle: (style) => set({ visualStyle: style }),
  approvalMode: 'ask',
  setApprovalMode: (mode) => set({ approvalMode: mode }),

  agentProfiles: [],
  setAgentProfiles: (profiles) => set({ agentProfiles: profiles }),
  selectedAgentProfileId: null,
  setSelectedAgentProfileId: (id) => set({ selectedAgentProfileId: id }),

  isSidebarOpen: false,
  setIsSidebarOpen: (open) => set({ isSidebarOpen: open }),
  isSidebarHiddenByArtifact: false,
  setIsSidebarHiddenByArtifact: (hidden) => set({ isSidebarHiddenByArtifact: hidden }),

  isMobile: false,
  setIsMobile: (mobile) => set({ isMobile: mobile }),

  activeStreamIds: new Set<string>(),
  setActiveStreamIds: (ids) => set({ activeStreamIds: ids }),

  artifact: null,
  setArtifact: (artifact) => set({ artifact }),

  sessionPanel: null,
  setSessionPanel: (sessionPanel) => set({ sessionPanel }),

  sessionWorkspaceOutputs: [],
  setSessionWorkspaceOutputs: (sessionWorkspaceOutputs) => set({ sessionWorkspaceOutputs }),

  sidebarOpen: false,
  setSidebarOpen: (sidebarOpen) => set({ sidebarOpen }),
  // 默认 520px：比原来的 420 宽一档，PPT 面板的 5 个按钮能完整横排。
  // 持久化到 localStorage，拖动后刷新不丢。
  sidebarWidth: (() => {
    try {
      const raw = localStorage.getItem('agenticos-sidebar-width');
      const n = raw ? Number.parseInt(raw, 10) : NaN;
      if (Number.isFinite(n) && n >= 360 && n <= 900) return n;
    } catch {
      /* localStorage 不可用（隐私模式）→ 用默认值 */
    }
    return 520;
  })(),
  setSidebarWidth: (width) => {
    // 上限按视口算（至少给对话区留 480px），而不是写死 900 ——
    // 1280 宽的屏幕上 900px 侧栏会把对话区压成竖排字。
    const viewport = typeof window !== 'undefined' ? window.innerWidth : 1440;
    const dynamicMax = viewport >= 768 ? Math.min(900, viewport - 480) : 900;
    const clamped = Math.min(dynamicMax, Math.max(360, Math.round(width)));
    set({ sidebarWidth: clamped });
    try {
      localStorage.setItem('agenticos-sidebar-width', String(clamped));
    } catch {
      /* 存不了就只保留内存态 */
    }
  },
  sidebarTabs: [],
  activeSidebarTabId: null,
  openSidebarTab: (tab) =>
    set((s) => ({
      sidebarOpen: true,
      sidebarTabs: s.sidebarTabs.some((t) => t.id === tab.id) ? s.sidebarTabs : [...s.sidebarTabs, tab],
      activeSidebarTabId: tab.id,
    })),
  closeSidebarTab: (id) =>
    set((s) => {
      const next = s.sidebarTabs.filter((t) => t.id !== id);
      return {
        sidebarTabs: next,
        activeSidebarTabId: s.activeSidebarTabId === id ? (next[next.length - 1]?.id ?? null) : s.activeSidebarTabId,
      };
    }),
  setActiveSidebarTab: (activeSidebarTabId) => set({ activeSidebarTabId }),
  closeSidebar: () => set({ sidebarOpen: false, sidebarTabs: [], activeSidebarTabId: null }),

  createNewChat: () =>
    set({
      chatMode: 'general',
      selectedAgentProfileId: null,
      artifact: null,
      inputValue: '',
      // 新会话必须清掉侧栏标签与打开态：否则上一个会话的文档/PPT 标签
      // 会留在新会话里，看起来像"新会话还开着旧文档"。
      sidebarOpen: false,
      sidebarTabs: [],
      activeSidebarTabId: null,
    }),
}));
