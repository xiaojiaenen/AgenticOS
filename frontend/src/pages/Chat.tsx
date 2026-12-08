import React, { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { motion, AnimatePresence, useScroll, useTransform } from 'motion/react';
import { useLocation } from 'react-router-dom';
import { toast } from 'sonner';
import { ChatMainArea } from '../components/chat/ChatMainArea';
import { ChatArtifactArea, preloadArtifactPanels } from '../components/chat/ChatArtifactArea';
import { IdeSidebar } from '../components/panel/IdeSidebar';
import { ResizableSidebar } from '../components/panel/ResizableSidebar';
import { SlideLivePreview } from '../components/ppt/SlideLivePreview';
import { DragOverlay } from '../components/chat/DragOverlay';
import { useChatSearch } from '../hooks/useChatSearch';
import { useChatSessions } from '../hooks/useChatSessions';
import { useChatScroll } from '../hooks/useChatScroll';
import { useChatStream } from '../hooks/useChatStream';
import { useSessionWorkspaceOutputs } from '../hooks/useSessionWorkspaceOutputs';
import { useRunTitleAwareness } from '../hooks/useRunTitleAwareness';
import { useDragAndDrop } from '../hooks/useDragAndDrop';
import { useChatStore } from '../stores/chatStore';
import { ChatContextProvider, type ChatContextValue } from '../contexts/ChatContext';
import { getMyAgents } from '../services/agentProfileService';
import { ChatInputHandle } from '../components/chat/ChatInput';
import { cn } from '../lib/utils';
import { UserInputPanel } from '../components/chat/UserInputPanel';
import { getSessionArtifacts, submitUserInput, type UserInputRequest } from '../services/agentService';
import { useRunControlStore } from '@/stores/activityStores';
import { emailArtifactFromApproval, isSameArtifact } from '@/lib/emailArtifact';
import {
  findRestorableArtifact,
  hasPendingArtifactHtml,
  shouldClearStaleArtifact,
} from '../lib/artifactSnapshots';
import { collectMessageTabs } from '../components/panel/tabs';
import type { VirtuosoHandle } from 'react-virtuoso';
import { isAdmin as isPlatformAdmin } from '@/services/authTokenStore';
export const Chat = () => {
  const location = useLocation();
  const initialMessage = location.state?.initialMessage as string | undefined;

  // ── Zustand store（UI 状态）──
  // 注意必须逐字段 selector 订阅：无参 useChatStore() 在每次 set()（包括
  // 每个按键）都会返回新 state 对象 → 整页跟着重渲染。
  const setInputValue = useChatStore((s) => s.setInputValue);
  const chatMode = useChatStore((s) => s.chatMode);
  const visualStyle = useChatStore((s) => s.visualStyle);
  const setChatMode = useChatStore((s) => s.setChatMode);
  const approvalMode = useChatStore((s) => s.approvalMode);
  const setApprovalMode = useChatStore((s) => s.setApprovalMode);
  // PPT 计划确认期间 0 页，预览面板据此显示"需要确认"提示
  const hasPendingDecision = useChatStore((s) => s.pendingDecisions.length > 0);
  const agentProfiles = useChatStore((s) => s.agentProfiles);
  const setAgentProfiles = useChatStore((s) => s.setAgentProfiles);
  const selectedAgentProfileId = useChatStore((s) => s.selectedAgentProfileId);
  const setSelectedAgentProfileId = useChatStore((s) => s.setSelectedAgentProfileId);
  const isSidebarOpen = useChatStore((s) => s.isSidebarOpen);
  const setIsSidebarOpen = useChatStore((s) => s.setIsSidebarOpen);
  const isMobile = useChatStore((s) => s.isMobile);
  const setIsMobile = useChatStore((s) => s.setIsMobile);
  const artifact = useChatStore((s) => s.artifact);
  const setArtifact = useChatStore((s) => s.setArtifact);
  /**
   * 产物面板是否**真的有内容可展示**。
   *
   * `artifact` 非空不等于能渲染：ppt / website 在拿到 html 或 artifactId
   * 之前只是占位，面板里是一片空白。用它判断布局宽度，避免"生成中就把
   * 聊天区压到 40%、右侧半屏空白"。
   */
  const hasArtifactContent = React.useMemo(() => {
    if (!artifact) return false;
    if (artifact.language === 'ppt' || artifact.language === 'website') {
      return Boolean(artifact.html || artifact.artifactId);
    }
    return true;
  }, [artifact]);
  const isSidebarHiddenByArtifact = useChatStore((s) => s.isSidebarHiddenByArtifact);
  const setIsSidebarHiddenByArtifact = useChatStore((s) => s.setIsSidebarHiddenByArtifact);
  const sidebarOpen = useChatStore((s) => s.sidebarOpen);
  const sidebarWidth = useChatStore((s) => s.sidebarWidth);
  const setSidebarWidth = useChatStore((s) => s.setSidebarWidth);
  const setSidebarOpen = useChatStore((s) => s.setSidebarOpen);
  const openTab = useChatStore((s) => s.openSidebarTab);

  // ── 会话管理 ──
  const {
    sessions, setSessions,
    currentSessionId, setCurrentSessionId,
    currentSession,
    applySessionState,
    loadSessionMessages,
    loadEarlierMessages,
    hasEarlierMessages,
    deleteSession: deleteSessionBackend,
    refreshSessions,
  } = useChatSessions();

  // ── 搜索 ──
  // 长会话虚拟化时消息可能未渲染进 DOM，搜索跳转需经 Virtuoso scrollToIndex 回退
  const virtuosoRef = useRef<VirtuosoHandle | null>(null);
  const virtualScrollToMessage = useCallback((messageId: string) => {
    const idx = (currentSession?.messages ?? []).findIndex((m) => m.id === messageId);
    if (idx >= 0) virtuosoRef.current?.scrollToIndex({ index: idx, align: 'center' });
  }, [currentSession?.messages]);
  const {
    searchQuery, setSearchQuery,
    showSearch, setShowSearch,
    searchCurrentIndex, searchMatches, nextMatch, prevMatch, activeMatchId,
  } = useChatSearch(currentSession, virtualScrollToMessage);

  // ── 滚动 ──
  const {
    scrollRef, messagesEndRef,
    isUserScrolledUp, scrollToBottom,
    handleJumpToBottom, handleScroll,
  } = useChatScroll();

  // ── Refs ──
  const chatInputRef = useRef<ChatInputHandle>(null);
  const isAdmin = isPlatformAdmin();

  // 「全部放行」仅管理员可用：非管理员若残留 full（如同会话内角色变更），
  // 菜单会回落显示「逐次确认」但发送仍按 full —— 这里统一纠正，保证显示与实际一致
  React.useEffect(() => {
    if (!isAdmin && approvalMode === 'full') setApprovalMode('auto');
  }, [isAdmin, approvalMode, setApprovalMode]);

  // ── 流式 ──
  const [userInputReq, setUserInputReq] = useState<UserInputRequest | null>(null);

  const {
    isLoading, error, setError, runStatus,
    handleSend, handleStopGeneration,
    handleApprovalDecision, handleDecisionMade,
  } = useChatStream({    sessions, currentSessionId, currentSession: currentSession ?? null,
    chatMode, visualStyle, approvalMode, selectedAgentProfileId,
    selectedAgent: agentProfiles.find((a) => a.id === selectedAgentProfileId) || null,
    setSessions, setCurrentSessionId,
    applySessionState, setArtifact, setInputValue,
    onUserInputRequired: setUserInputReq,
    // 接上 API 审批回调（面板 UI 由 toolCalls 驱动，此处保留扩展点）
    onApiApprovalRequired: () => {
      /* api_approval_required 已在 agentService 转为 toolCalls，触发 PendingApprovalPanel */
    },
  });

  // 浏览器标签页的运行状态感知（环境感知：切去别的标签页也能知道在跑/跑完）
  useRunTitleAwareness(runStatus.phase, runStatus.label);

  // 把「停止生成」交给灵动岛：岛挂在 App 根，拿不到这个 hook 的闭包，
  // 通过小 store 交接（卸载时清空 —— 离开聊天页后岛上就不该有这个按钮）。
  const registerStop = useRunControlStore((s) => s.register);
  const clearStop = useRunControlStore((s) => s.clear);
  React.useEffect(() => {
    registerStop(handleStopGeneration);
    return () => clearStop();
  }, [registerStop, clearStop, handleStopGeneration]);

  // 会话切换时清空侧栏标签（保留展开态）。
  //
  // sidebarTabs 是全局状态，此前不随会话切换重置：新开/切到别的会话，
  // 侧栏里还挂着上一个会话的文档/PPT 标签，点开是旧内容 —— 用户描述成
  // 「切换会话后侧栏没有切换」。产物是会话级的，标签也必须会话级。
  // 只清标签不清 sidebarOpen：入口页（文件/产物库/运行日志）本身按会话
  // 取数，保持展开更顺手，不会串内容。
  React.useEffect(() => {
    useChatStore.setState({ sidebarTabs: [], activeSidebarTabId: null });
  }, [currentSessionId]);

  // 会话面板与产物互斥的兜底：右侧栏同一时刻只显示一个视图。
  // 方向很重要 —— 用户点「展开侧栏」时侧栏优先：清掉当前的产物预览，
  // 由侧栏的「产物」标签接管（那里能按类型筛选整个会话的产物）。
  // 反过来（产物打开就关侧栏）会让刚点开的侧栏瞬间消失。
  React.useEffect(() => {
    if (artifact && sidebarOpen) setArtifact(null);
  }, [artifact, sidebarOpen, setArtifact]);

  // ── 派生状态 ──
  const currentSessionMessages = currentSession?.messages ?? [];
  const isStreamingResponse = isLoading && currentSessionMessages[currentSessionMessages.length - 1]?.role === 'model';
  const isWideConversation = !artifact && !sidebarOpen && !isMobile;

  // 会话工作区产物：会话切换 / 一轮结束后拉一次，供消息 footer 计数、
  // 侧栏产物库与自动展示共用。hook 内部只按会话拉取，不会每条消息发请求。
  const { sessionWorkspaceOutputs } = useSessionWorkspaceOutputs(currentSessionId, currentSessionMessages);
  const pendingApprovals = useMemo(
    () => currentSessionMessages
      .flatMap((m) => m.toolCalls || [])
      .filter((t) => t.status === 'approval_required' && t.approvalId),
    [currentSessionMessages],
  );
  const isModeLocked = !!currentSession && currentSession.messages.length > 0;

  // ── 检测 send_email 审批请求，自动打开邮件预览面板 ──
  useEffect(() => {
    // 同时检查英文名和中文名（后端会转换为中文显示名）
    const emailApproval = pendingApprovals.find(
      (t) => t.name === 'send_email' || t.name === '发送邮件'
    );
    if (!emailApproval || !emailApproval.arguments) return;

    // 不劫持用户正在查看的制品面板（PPT/网站/表格）：流式期间一旦出现
    // send_email 审批就 setArtifact，会把用户正在看的预览直接顶掉
    if (artifact && artifact.language !== 'email') return;

    const next = emailArtifactFromApproval(emailApproval.arguments, emailApproval.approvalId || '');
    if (!next) return;

    // **必须做内容比较**：本 effect 依赖 artifact，若无条件 setArtifact，
    // 每次新建的对象都会让 artifact 引用变化 → effect 重跑 → 无限循环
    // （React error #185: Maximum update depth exceeded），发邮件时必现。
    if (!isSameArtifact(artifact, next)) setArtifact(next);
  }, [pendingApprovals, setArtifact, artifact]);

  // ── 拖放 ──
  const { isDragging, handleDragEnter, handleDragOver, handleDragLeave, handleDrop } = useDragAndDrop();
  const onDrop = (e: React.DragEvent) => handleDrop(e, (files) => chatInputRef.current?.addFiles(files));  // ── 制品面板 ──
  const { scrollYProgress } = useScroll({ container: scrollRef });
  const borderColor = useTransform(scrollYProgress, [0, 0.2, 1], ['rgba(255,255,255,0.7)', 'rgba(255,255,255,1)', 'rgba(56,189,248,0.4)']);

  // ── 回调 ──
  const deleteSession = useCallback(async (id: string, e?: React.MouseEvent) => {
    e?.stopPropagation();
    const wasCurrent = currentSessionId === id;
    if (wasCurrent) {
      setArtifact(null);
      setChatMode('general');
      setSelectedAgentProfileId(null);
    }
    const ok = await deleteSessionBackend(id);
    if (!ok) {
      toast.error('删除对话失败，请稍后重试');
      if (wasCurrent) {
        const restored = useChatStore.getState().sessions.find((s) => s.id === id);
        if (restored?.mode) setChatMode(restored.mode);
        setSelectedAgentProfileId(restored?.agentProfileId ?? null);
      }
    }
  }, [currentSessionId, deleteSessionBackend, setArtifact, setChatMode, setSelectedAgentProfileId]);

  // 点消息里的产物卡 → 在 IDE 式侧栏开一个标签（用户要求：点某个产物
  // 就打开一个标签，而不是顶掉整个右侧产物区）。文档/表格仍可走主预览区
  // （Univer 编辑器需要宽度），标签里给一键跳转。
  const handleOpenArtifact = useCallback((next: any) => {
    const kindMap: Record<string, 'ppt' | 'website' | 'document' | 'sheet' | 'image' | 'file' | 'log'> = {
      ppt: 'ppt',
      website: 'website',
      document: 'document',
      spreadsheet: 'sheet',
      email: 'document',
      html: 'document',
      svg: 'document',
    };
    const kind = kindMap[next?.language];
    if (!kind) {
      setArtifact(next);
      return;
    }
    setSidebarOpen(true);
    openTab({
      id: `${kind}:${next?.artifactId || next?.title || next?.approvalId || Date.now()}`,
      kind,
      title: next?.title || next?.to || next?.subject || '产物',
      artifact: next,
    });
  }, [openTab, setArtifact, setSidebarOpen]);

  const handlePptThemeChange = useCallback((newHtml: string, theme: string) => {
    if (artifact && artifact.language === 'ppt') {
      setArtifact({ ...artifact, html: newHtml, theme });
    }
  }, [artifact, setArtifact]);

  const handleEmailConfirm = useCallback(async (approvalId: string) => {
    const ok = await handleApprovalDecision(approvalId, 'approved');
    if (ok !== false) setArtifact(null);
  }, [handleApprovalDecision, setArtifact]);

  const handleEmailCancel = useCallback(async (approvalId: string) => {
    const ok = await handleApprovalDecision(approvalId, 'rejected');
    if (ok !== false) setArtifact(null);
  }, [handleApprovalDecision, setArtifact]);

  const handleUserInputSubmit = useCallback(async (values: Record<string, string>) => {
    if (!userInputReq) return;
    const targetSession = userInputReq.session_id || currentSessionId;
    if (!targetSession) return;
    try {
      await submitUserInput(targetSession, userInputReq.api_name, values);
      setUserInputReq(null);
    } catch (err) {
      console.error('Submit user input error:', err);
      setError(err instanceof Error ? err.message : '提交参数失败');
      throw err;
    }
  }, [userInputReq, currentSessionId, setError]);

  const handleAgentProfileChange = useCallback((profile: any) => {
    setSelectedAgentProfileId(profile?.id ?? null);
    if (profile) setChatMode(profile.response_mode);
  }, [setSelectedAgentProfileId, setChatMode]);

  const onSuggestionClick = useCallback((text: string) => setInputValue(text), [setInputValue]);

  // ── Effects ──
  // 会话切换时同步模式和智能体
  useEffect(() => {
    if (currentSessionId && currentSession?.mode) {
      setChatMode(currentSession.mode);
      setSelectedAgentProfileId(currentSession.agentProfileId ?? null);
    }
  }, [currentSessionId, currentSession?.mode, currentSession?.agentProfileId]);

  // Univer 编辑器代码预取：会话里一出现文档/表格产物就趁空闲加载 chunk，
  // 用户点开时只剩 SDK 初始化（否则首次点开要等 1.7MB 下载 + 初始化 ≈ 8 秒）。
  const hasDocArtifact = currentSessionMessages.some((m) => m.documentArtifact?.status === 'ready');
  const hasSheetArtifact = currentSessionMessages.some((m) => m.sheetArtifact?.status === 'ready');
  React.useEffect(() => {
    const kinds: Array<'document' | 'sheet'> = [];
    if (hasDocArtifact) kinds.push('document');
    if (hasSheetArtifact) kinds.push('sheet');
    if (kinds.length > 0) preloadArtifactPanels(kinds);
  }, [hasDocArtifact, hasSheetArtifact]);

  // 会话切换时：从后端加载消息（仅依赖 sessionId，避免流式增长重复触发）
  // 只订阅「当前会话是否已在本地列表里」这个布尔量：直接用 sessions 做依赖
  // 会因流式每帧换引用导致本 effect 疯狂重跑（重复回源 + 竞态清面板）。
  const currentSessionCached = sessions.some((s) => s.id === currentSessionId);

  useEffect(() => {
    if (!currentSessionId) return;
    const session = sessions.find(s => s.id === currentSessionId);
    if (!session) {
      // 会话不在本地缓存里（作品库/分享链接直接跳进来、换设备打开历史会话）：
      // 旧实现直接 return，用户看到的是一条空对话。这里先回源拉会话列表，
      // 列表合并后本 effect 会因 sessions 变化重跑并正常加载消息。
      void refreshSessions();
      return;
    }
    // 切换会话时总是回源一次：loadSessionMessages 内部会并行请求消息与产物，
    // 缓存已有消息时走短路，不会重复拉消息，但产物必须查——
    // 否则"生成过但缓存里没有 artifact 痕迹"的会话永远打不开预览。
    void loadSessionMessages(currentSessionId).finally(() => {
      // 回源补全 artifact HTML 后显式触发产物恢复 effect 重跑一次。
      // 用 token 而非依赖 currentSession（流式每帧都会换引用，会重复回源 +
      // 迟到响应清掉用户刚打开的面板）。
      setArtifactRefreshToken((n) => n + 1);
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [currentSessionId, currentSessionCached]);

  // 恢复 artifact 面板。
  //
  // 依赖刻意只放 currentSessionId + 显式刷新 token，**不放 currentSession**：
  // 流式期间每帧 setSessions 都会换 currentSession 引用，旧实现因此每帧重跑本
  // effect、重发 getSessionArtifacts —— 迟到的「无产物」响应会把用户刚手动打开
  // 的产物面板清掉。需要消息元数据 / 当前面板时一律通过 ref 读最新值。
  const artifactRestoredSessionRef = useRef<string | null>(null);
  const currentSessionRef = useRef(currentSession);
  const artifactRef = useRef(artifact);
  const [artifactRefreshToken, setArtifactRefreshToken] = useState(0);
  useEffect(() => {
    currentSessionRef.current = currentSession;
    artifactRef.current = artifact;
  }, [currentSession, artifact]);

  useEffect(() => {
    const session = currentSessionRef.current;
    if (!currentSessionId) {
      artifactRestoredSessionRef.current = null;
      setArtifact(null);
      return;
    }
    // 每个会话只恢复一次；流式过程中 messages 变化不再触发清空
    if (artifactRestoredSessionRef.current === currentSessionId) return;

    // 切换会话时先关闭上一个会话的产物面板：等新会话消息加载期间，
    // 旧面板若继续挂着，用户会以为"新网站预览还是上一个的内容"。
    // 仅在消息确实已加载完（且本会话无产物）时才由后续逻辑收尾。
    const messages = session?.messages || [];
    if (messages.length === 0) {
      setArtifact(null);
      return;
    }

    // 缓存剥离了 artifact HTML，等待 loadSessionMessages 回源补全后再恢复预览；
    // 此时不标记 restored，回源完成（token 变化）后本 effect 重新执行。
    if (hasPendingArtifactHtml(messages)) return;

    // 标记已恢复必须发生在异步分支**之前**：无 PPT/网站产物时走 getSessionArtifacts
    // 的 else 分支，若把标记留在分支之后（旧代码 427 行）就永远执行不到 ——
    // 每次 setArtifact 都重跑本 effect，重复回源且响应竞态清面板。
    artifactRestoredSessionRef.current = currentSessionId;

    const restorable = findRestorableArtifact(messages);

    // 优先恢复 PPT，其次网站（findRestorableArtifact 已按优先级 + 从后往前挑选）
    //
    // 恢复到**标签式侧栏**（IdeSidebar）而不是旧的产物抽屉
    // （ChatArtifactArea）：旧抽屉没有标签条，用户刷新后看到「自动打开的
    // 侧边栏没有标签」。标签直接复用 collectMessageTabs 的构造（与消息卡片
    // 点开同一口径：id=ppt:<artifactId>），之后点同一产物不会开重复标签。
    if (restorable === 'ppt') {
      const tab = [...collectMessageTabs(messages, currentSessionId ?? '')]
        .reverse()
        .find((t) => t.artifact?.language === 'ppt' && Boolean(t.artifact.html));
      if (tab) openTab(tab);
    } else if (restorable === 'website') {
      const tab = [...collectMessageTabs(messages, currentSessionId ?? '')]
        .reverse()
        .find(
          (t) =>
            t.kind === 'website' &&
            ((t.artifact?.language === 'website' && Boolean(t.artifact.html)) || Boolean(t.projectSlug)),
        );
      if (tab) openTab(tab);
    } else {
      // 表格快照体量大，不随消息缓存下发（localStorage 存不下也没必要），
      // 所以这里统一回源探测一次：会话里确实有表格才恢复，否则清空面板。
      let cancelled = false;
      void getSessionArtifacts(currentSessionId)
        .then((response) => {
          if (cancelled) return;
          const sheetLatest = response.sheet_artifact;
          const docLatest = response.document_artifact;
          if (sheetLatest) {
            setArtifact({
              language: 'spreadsheet',
              artifactId: sheetLatest.artifact_id,
              title: sheetLatest.title,
              snapshot: sheetLatest.snapshot,
              sheetNames: sheetLatest.sheet_names ?? [],
              sheetCount: sheetLatest.sheet_count ?? 0,
              sessionId: currentSessionId,
            });
          } else if (docLatest) {
            const body = (docLatest.snapshot?.body ?? {}) as { dataStream?: string };
            setArtifact({
              language: 'document',
              artifactId: docLatest.artifact_id,
              title: docLatest.title,
              snapshot: docLatest.snapshot,
              charCount:
                docLatest.char_count ??
                (body.dataStream ?? '').replace(/\r/g, '').length,
              sessionId: currentSessionId,
            });
          } else {
            // 会话里确实没有任何产物。清理要克制：只清「确认属于其他会话」的
            // 面板。流式刚设置的产物不带 sessionId（也没必要带），无条件清空
            // 会把它立刻打掉 —— 文档面板当初就是这么消失的。
            // 读 ref 而非闭包：回源期间用户可能已手动打开某产物，闭包里的
            // artifact 是旧值，用它判断会把刚打开的面板误清掉。
            if (shouldClearStaleArtifact(artifactRef.current as { sessionId?: string } | null, currentSessionId)) setArtifact(null);
          }
        })
        .catch((err) => {
          if (!cancelled) console.warn('恢复表格/文档产物失败:', err);
        });
      return () => {
        cancelled = true;
      };
    }
    // 刻意不依赖 messages.length / currentSession：用 ref + 显式 token 保证
    // 仅在会话切换 / 回源完成时恢复，不在流式每帧重跑
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [currentSessionId, artifactRefreshToken]);

  // 加载智能体列表
  const [agentProfilesLoaded, setAgentProfilesLoaded] = useState(false);
  const [agentsError, setAgentsError] = useState<string | null>(null);
  const loadAgentProfiles = useCallback(() => {
    setAgentsError(null);
    getMyAgents()
      .then((response) => {
        setAgentProfiles(response.items);
        const initialState = location.state as {
          agentProfileId?: number;
          mode?: string;
          approvalMode?: 'ask' | 'auto' | 'full';
        } | null;
        // 首页选的审批档位必须在自动发送首条消息前写入 store ——
        // auto-send 等 agentProfilesLoaded 才触发，与这里同一批 set，
        // 因此 handleSend 拿到的是更新后的 approvalMode。
        if (
          initialState?.approvalMode === 'ask' ||
          initialState?.approvalMode === 'auto' ||
          initialState?.approvalMode === 'full'
        ) {
          setApprovalMode(initialState.approvalMode);
        }
        const requestedMode = initialState?.mode as typeof chatMode | undefined;
        const initialProfileId = initialState?.agentProfileId;
        if (requestedMode) {
          setChatMode(requestedMode);
          const matchedProfile =
            (initialProfileId
              ? response.items.find((item) => item.id === initialProfileId && item.response_mode === requestedMode)
              : undefined) ||
            response.items.find((item) => item.response_mode === requestedMode);
          setSelectedAgentProfileId(matchedProfile?.id ?? null);
          return;
        }
        if (initialProfileId) {
          const initialProfile = response.items.find((item) => item.id === initialProfileId);
          if (initialProfile) {
            setChatMode(initialProfile.response_mode);
            setSelectedAgentProfileId(initialProfile.id);
            return;
          }
        }
        const defaultAgent = response.items.find((a) => a.response_mode === chatMode);
        if (defaultAgent) setSelectedAgentProfileId(defaultAgent.id);
      })
      .catch((err) => {
        // 不能只 console.error：智能体列表加载失败时选择器为空，用户需要看到原因并可重试
        console.error('Load agents error:', err);
        setAgentsError(err instanceof Error ? err.message : '智能体列表加载失败');
      })
      .finally(() => setAgentProfilesLoaded(true));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    loadAgentProfiles();
  }, [loadAgentProfiles]);

  // 从智能体广场「对话」跳转到已挂载的 /chat 时，location.state 不会让上面的
  // 挂载期 effect 重跑 → 之前会静默落回默认智能体。这里按导航 key 再应用一次。
  useEffect(() => {
    const st = location.state as {
      agentProfileId?: number;
      mode?: string;
      openSessionId?: string;
      openArtifactKind?: 'document' | 'sheet';
    } | null;
    // 作品库点文档/表格 → 站内打开对应会话，artifact 恢复 effect 会据此
    // 调 getSessionArtifacts 打开 Univer 编辑器。
    if (st?.openSessionId) {
      setCurrentSessionId(st.openSessionId);
      setArtifactRefreshToken((n) => n + 1);
    }
    if (!st?.agentProfileId) return;
    const profile = agentProfiles.find((a) => a.id === st.agentProfileId);
    if (!profile) return;
    setChatMode(profile.response_mode as typeof chatMode);
    setSelectedAgentProfileId(profile.id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location.key, agentProfiles]);

  // Auto-select default agent
  useEffect(() => {
    if (selectedAgentProfileId !== null || agentProfiles.length === 0) return;
    const defaultAgent = agentProfiles.find((a) => a.response_mode === chatMode);
    if (defaultAgent) setSelectedAgentProfileId(defaultAgent.id);
  }, [chatMode, agentProfiles, selectedAgentProfileId]);

  // 智能体被删除时清除关联
  useEffect(() => {
    if (selectedAgentProfileId && !agentProfiles.some((a) => a.id === selectedAgentProfileId)) {
      setSelectedAgentProfileId(null);
      setSessions((prev) =>
        prev.map((s) => s.id === currentSessionId ? { ...s, agentProfileId: null, agentName: undefined } : s),
      );
    }
  }, [agentProfiles, selectedAgentProfileId, currentSessionId]);

  // 响应式处理
  useEffect(() => {
    const handleResize = () => {
      const mobile = window.innerWidth < 768;
      setIsMobile(mobile);
      if (!mobile) setIsSidebarOpen(true);
      else setIsSidebarOpen(false);
    };
    window.addEventListener('resize', handleResize);
    handleResize();
    return () => window.removeEventListener('resize', handleResize);
  }, []);

  // Escape 键关闭移动端侧边栏
  useEffect(() => {
    if (!isMobile || !isSidebarOpen) return;
    const handleKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setIsSidebarOpen(false); };
    window.addEventListener('keydown', handleKey);
    return () => window.removeEventListener('keydown', handleKey);
  }, [isMobile, isSidebarOpen]);

  // 自动滚动 - 当用户主动向上滚动时，不自动跳到底部（仅监听当前会话末尾变化）
  const lastModelMsg = currentSessionMessages[currentSessionMessages.length - 1];
  const scrollSignal = `${currentSessionMessages.length}:${lastModelMsg?.text?.length ?? 0}:${lastModelMsg?.reasoningText?.length ?? 0}:${lastModelMsg?.toolCalls?.length ?? 0}`;
  useEffect(() => {
    if (isUserScrolledUp) return;
    const frame = window.requestAnimationFrame(() => scrollToBottom(isStreamingResponse ? 'auto' : 'smooth'));
    return () => window.cancelAnimationFrame(frame);
  }, [scrollSignal, currentSessionId, isLoading, isUserScrolledUp, isStreamingResponse, scrollToBottom]);

  // 自动收起错误提示
  useEffect(() => {
    if (error) {
      const timer = setTimeout(() => setError(null), 15000);
      return () => clearTimeout(timer);
    }
  }, [error]);

  // 处理首页带过来的首条消息
  // 必须等智能体列表加载完成后再发：否则 selectedAgentProfileId 还是 null，
  // 首页选中的智能体（如 PPT 设计师）会丢失，请求退回通用助手模式。
  //
  // **必须强制新会话**：useChatSessions 会从 localStorage 恢复上次打开的
  // currentSessionId，直接 handleSend 会把首页这条消息追加进老对话；
  // 后端以请求里的 agent_profile_id 更新会话后，老对话的智能体也跟着变了。
  const initialMessageSent = useRef(false);
  useEffect(() => {
    if (initialMessage && !initialMessageSent.current && agentProfilesLoaded) {
      initialMessageSent.current = true;
      // 先清空当前会话：新一轮的 isLoading 判定依赖 currentSessionId 为空，
      // 同时避免产物恢复逻辑还挂着上一个会话的面板。
      setCurrentSessionId(null);
      setArtifact(null);
      void handleSend(initialMessage, undefined, 'composer', { newSession: true });
      window.history.replaceState({}, document.title);
    }
  }, [initialMessage, agentProfilesLoaded]);

  // 右侧栏（产物预览 / 多标签侧栏）打开时自动收起左侧会话列表
  useEffect(() => {
    const rightPanelOpen = !!artifact || sidebarOpen;
    if (rightPanelOpen && isSidebarOpen && !isMobile) {
      setIsSidebarOpen(false);
      setIsSidebarHiddenByArtifact(true);
    } else if (!rightPanelOpen && isSidebarHiddenByArtifact && !isMobile) {
      setIsSidebarOpen(true);
      setIsSidebarHiddenByArtifact(false);
    }
  }, [artifact, sidebarOpen, isMobile, isSidebarOpen, isSidebarHiddenByArtifact, setIsSidebarOpen, setIsSidebarHiddenByArtifact]);

  // ── Context Value ──
  // R3-2：数据类状态（sessions/currentSession/runStatus/pendingDecisions/
  // error）已迁入 chatStore，这里只下发动作与派生标志 —— context 的依赖里
  // 不再直接包含 sessions（pendingApprovals 随流式变化除外）。
  const ctxValue: ChatContextValue = useMemo(() => ({
    isLoading, handleSend, handleStopGeneration,
    handleApprovalDecision, handleDecisionMade,
    scrollRef, messagesEndRef, isUserScrolledUp,
    scrollToBottom, handleJumpToBottom, handleScroll,
    virtuosoRef,
    showSearch, setShowSearch, searchQuery, setSearchQuery,
    searchCurrentIndex, searchMatchesCount: searchMatches.length,
    activeMatchId, prevMatch, nextMatch,
    chatInputRef,
    isStreamingResponse, isWideConversation,
    pendingApprovals, isModeLocked, isAdmin,
    onSuggestionClick, onOpenArtifact: handleOpenArtifact,
    onAgentProfileChange: handleAgentProfileChange,
    deleteSession,
    loadEarlierMessages,
    hasEarlierMessages,
  }), [
    // 回调类字段：补齐依赖避免 stale closure（handleSend 等已在 useChatStream 内稳定化）
    isLoading, isUserScrolledUp, showSearch, searchQuery, searchCurrentIndex,
    searchMatches.length, activeMatchId, isStreamingResponse,
    isWideConversation, pendingApprovals, isModeLocked, isAdmin,
    handleSend, handleStopGeneration,
    handleApprovalDecision, handleDecisionMade,
    scrollToBottom, handleJumpToBottom, handleScroll,
    setShowSearch, setSearchQuery, prevMatch, nextMatch,
    onSuggestionClick, handleOpenArtifact, handleAgentProfileChange, deleteSession,
    loadEarlierMessages, hasEarlierMessages,
  ]);

  return (
    <motion.div
      key="chat"
      /* 挂载即可见：整页可见性不依赖 motion 入场（防懒加载竞态白屏） */
      initial={false}
      exit={{ opacity: 0, y: -6 }}
      transition={{ duration: 0.2, ease: [0.16, 1, 0.3, 1] }}
      onDragEnter={handleDragEnter}
      onDragOver={handleDragOver}
      onDragLeave={handleDragLeave}
      onDrop={onDrop}
      className={cn(
        "flex h-full font-sans overflow-hidden relative",
        "text-[var(--foreground)] bg-transparent",
      )
      }>
      <DragOverlay isDragging={isDragging} />

      {/* 智能体列表加载失败：顶部常驻提示 + 重试 */}
      {agentsError && (
        <div
          role="alert"
          className="absolute inset-x-0 top-0 z-40 flex items-center justify-center px-4 pt-3"
        >
          <div className="flex items-center gap-3 rounded-full border border-rose-200 bg-rose-50/95 px-4 py-2 text-sm font-medium text-rose-700 shadow-md backdrop-blur-xl dark:border-rose-500/40 dark:bg-rose-500/15 dark:text-rose-200">
            <span>智能体列表加载失败：{agentsError}</span>
            <button
              type="button"
              onClick={loadAgentProfiles}
              className="rounded-full bg-rose-600 px-3 py-1 text-xs font-semibold text-white transition-colors hover:bg-rose-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-rose-400"
            >
              重试
            </button>
          </div>
        </div>
      )}

      {/* 背景装饰统一由 AppShell 暖珊瑚+天蓝+青绿弥散光晕承接，此处不再叠加靛蓝背景 */}

      {/* 移动端侧边栏遮罩 */}
      <AnimatePresence>
        {isMobile && isSidebarOpen && (
          <motion.div
            initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}
            onClick={() => setIsSidebarOpen(false)}
            className="fixed inset-0 bg-black/30 backdrop-blur-sm z-10"
          />
        )}
      </AnimatePresence>

      {/* 对话列表已统一收敛进 AppShell 左侧栏滑动面板，此处不再重复渲染双侧栏 */}

      {/* 主区域（1:1 对齐原型截图 2：左右双圆角毛玻璃卡片 + gap-3 呼吸间距） */}
      <ChatContextProvider value={ctxValue}>
        <div className="relative flex flex-1 gap-3 overflow-hidden px-1 pb-1 sm:px-3">
          <main
            id="main-content"
            className={cn(
              "aos-glass-surface rounded-2xl flex flex-col h-full overflow-hidden transition-all duration-500 ease-[0.16,1,0.3,1] min-w-0 relative",
              // 制品面板 / 多标签侧栏占宽时聊天区兜底 40%；中屏给最小宽度，
              // 避免被压到不可读。
              //
              // 判据是 hasArtifactContent 而不是 artifact 非空：产物对象在
              // 「生成中」也被创建（status=generating，没有 html），只看
              // 非空会在还没内容时就把聊天区压到 40% —— 用户看到"界面样式
              // 突然变了、右侧一大片空白/纯黑"就是这个。
              //
              // 侧栏已可拖拽调宽，所以这里**不再用固定 40%**：让 main 用
              // flex-1 吃掉剩余空间，宽度由侧栏实际宽度决定。原来写死 40%
              // 时，侧栏拖到 700px 会让两者相加超出容器、对话区被二次压扁
              // （截图里气泡文字竖排）。
              hasArtifactContent || sidebarOpen
                ? "w-full min-w-0 flex-1 md:min-w-[380px] lg:min-w-[440px]"
                : "w-full min-w-0 flex-1",
              isWideConversation && "px-4 lg:px-8 xl:px-10",
            )}
          >
            <ChatMainArea />
            {userInputReq &&
              (!userInputReq.session_id ||
                userInputReq.session_id === currentSessionId ||
                // 新建对话的本地 id 在前端被后端重命名过：两边都没有
                // currentSessionId 时也显示（首次对话尚未绑定会话）
                currentSessionId == null) && (
                <div className="absolute inset-x-0 bottom-0 z-30 px-4 pb-4">
                  <UserInputPanel
                    request={userInputReq}
                    onSubmit={handleUserInputSubmit}
                    onDismiss={() => setUserInputReq(null)}
                  />
                </div>
              )}
          </main>
          {/* 生成中的实时预览（主区域右栏）。
              只在**没开侧栏**时出现 —— 侧栏自己会渲染同一份预览
              （IdeSidebar 的 isPptStreaming），两处都显示会重复抢宽度。
              产物一就绪就交给 ChatArtifactArea 的 PptArtifactPanel。 */}
          <AnimatePresence>
            {chatMode === 'ppt' && !hasArtifactContent && !sidebarOpen && (
              <SlideLivePreview
                sessionId={currentSessionId}
                isStreaming={isStreamingResponse}
                hasArtifact={hasArtifactContent}
                hasPendingDecision={hasPendingDecision}
              />
            )}
          </AnimatePresence>
          <ChatArtifactArea
            artifact={sidebarOpen || !hasArtifactContent ? null : artifact}
            onClose={() => setArtifact(null)}
            borderColor={borderColor}
            onPptThemeChange={handlePptThemeChange}
            onEmailConfirm={handleEmailConfirm}
            onEmailCancel={handleEmailCancel}
            onSwitchArtifact={(next) => setArtifact(next)}
            sessionId={currentSessionId}
          />
          {sidebarOpen && (
            /* 桌面端：可拖拽调整宽度（默认 520px，双击分隔条恢复）。
               移动端仍是覆盖式抽屉 —— 375px 屏幕上并排会把气泡挤到竖排字。 */
            <ResizableSidebar
              width={sidebarWidth}
              onWidthChange={setSidebarWidth}
            >
              <IdeSidebar
                sessionId={currentSessionId}
                messages={currentSession?.messages ?? []}
                isPptStreaming={chatMode === 'ppt' && isStreamingResponse && !hasArtifactContent}
                workspaceOutputs={sessionWorkspaceOutputs}
              />
            </ResizableSidebar>
          )}
        </div>
      </ChatContextProvider>
    </motion.div>
  );
};
