/**
 * 公开智能体聊天页（/app/:slug）—— 一键发布产物的访客入口。
 *
 * 不要求登录：信息来自 GET /public/agents/{slug}，对话走
 * POST /public/agents/{slug}/chat（SSE）。独立轻量 SSE 客户端，
 * 不复用主聊天的会话列表/审批/产物状态机（公开页用不到）。
 *
 * 但**事件语义与主路径一致**：
 * - 用 lib/sse.ts 的 parseSseChunk 解析，不自己手写 event/data 切分；
 * - `error` 事件是服务端错误，显示错误横幅（不是当文本追加）；
 * - 只传服务端签发的 session_token 续会话，绝不回传 session_id。
 *
 * ?embed=1 = iframe 嵌入形态（widget.js 气泡打开的就是它）。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useParams, useSearchParams } from 'react-router-dom';
import { motion } from 'motion/react';
import {
  BookMarked,
  Check,
  Copy,
  Loader2,
  Lock,
  Paperclip,
  RotateCcw,
  SendHorizontal,
  Sparkles,
  Square,
  X,
} from 'lucide-react';
import { PublicMarkdown } from '../components/public/PublicMarkdown';
import { ChartMessage, type ChartMessagePayload } from '../components/a2ui/ChartMessage';
import { A2uiRenderer } from '../components/a2ui/A2uiRenderer';
import { parseSseChunk, parseSseData } from '../lib/sse';

interface ChatItem {
  id: string;
  role: 'user' | 'assistant';
  text: string;
  /** 服务端错误（与本轮回答区分，单独展示） */
  error?: string;
  /** 图表（render_chart 事件产出） */
  charts?: ChartMessagePayload[];
  /** 工具调用摘要（只显示名字与状态，不暴露参数/结果细节） */
  tools?: Array<{ name: string; status: string }>;
  /** 生成式 UI 消息序列（a2ui 事件累积，交给 A2uiRenderer 渲染） */
  a2uiMessages?: Array<Record<string, unknown>>;
  /** 产物（artifact_ready 事件产出，如 PPT/网站/表格） */
  artifacts?: Array<{ type: string; title?: string; url?: string }>;
  /** 引用溯源（知识库检索来源，展示为 chip） */
  sources?: Array<{ title: string; kb?: string }>;
}

interface PublicAgentInfo {
  name: string;
  avatar: string | null;
  welcome: string;
  require_code: boolean;
  /** 发布者配置（可选，后端未下发时用默认值） */
  suggestions?: string[];
  theme?: 'auto' | 'light' | 'dark';
  allow_upload?: boolean;
  daily_quota?: number;
  /** 分享卡描述（OpenGraph） */
  description?: string;
  /** 分享卡配图（绝对 URL） */
  og_image?: string | null;
}

/** 写入 OpenGraph/Twitter 分享卡 meta。
 *
 * 注意：这只对**执行 JS 的**爬虫（Google/Bing）有效。Twitter/微信/钉钉
 * 不执行 JS，必须靠服务端渲染 —— nginx 按 User-Agent 分流到
 * `/api/v1/public/agents/{slug}/og`，那里有同一份数据的服务端 HTML。
 * 两处并存是为了「真人页面 + 主流搜索引擎」都有正确的分享卡。
 */
function applyOpenGraph(info: PublicAgentInfo, slug: string): void {
  const setMeta = (attr: 'property' | 'name', key: string, content: string) => {
    let el = document.head.querySelector<HTMLMetaElement>(`meta[${attr}="${key}"]`);
    if (!el) {
      el = document.createElement('meta');
      el.setAttribute(attr, key);
      document.head.appendChild(el);
    }
    el.setAttribute('content', content);
  };
  const title = info.name || 'AI 智能体';
  const description = info.description || info.welcome || '基于 AgenticOS 构建的 AI 智能体';
  document.title = title;
  setMeta('property', 'og:type', 'website');
  setMeta('property', 'og:title', title);
  setMeta('property', 'og:description', description);
  setMeta('property', 'og:url', `${window.location.origin}/app/${slug}`);
  setMeta('name', 'twitter:card', info.og_image ? 'summary_large_image' : 'summary');
  setMeta('name', 'twitter:title', title);
  setMeta('name', 'twitter:description', description);
  if (info.og_image) {
    setMeta('property', 'og:image', info.og_image);
    setMeta('name', 'twitter:image', info.og_image);
  }
}

type ErrorKind = 'network' | 'quota' | 'auth' | 'server' | null;

const sessionStorageKey = (slug: string) => `agenticos:public:${slug}`;

export const PublicAgentChat = () => {
  const { slug = '' } = useParams();
  const [searchParams] = useSearchParams();
  const embedMode = searchParams.get('embed') === '1';

  const [info, setInfo] = useState<PublicAgentInfo | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [accessCode, setAccessCode] = useState('');
  const [codeRequired, setCodeRequired] = useState(false);
  const [items, setItems] = useState<ChatItem[]>([]);
  const [input, setInput] = useState('');
  const [streaming, setStreaming] = useState(false);
  /** 已上传的附件（受 allow_upload 控制）。relPath 随消息一起发给智能体。 */
  const [attachments, setAttachments] = useState<Array<{ name: string; relPath: string }>>([]);
  const [uploading, setUploading] = useState(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [errorKind, setErrorKind] = useState<ErrorKind>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  // 服务端签发的匿名会话 token。公开页不接受客户端自报 session_id
  // （那会让人读到别人的会话历史），续会话只能靠这个 token。
  const [sessionToken, setSessionToken] = useState<string | null>(null);
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const aliveRef = useRef(true);

  // ── 会话持久化：sessionStorage 按 slug 分键，刷新后历史仍在 ──────────
  useEffect(() => {
    aliveRef.current = true;
    if (!slug) return;
    try {
      const raw = sessionStorage.getItem(sessionStorageKey(slug));
      if (raw) {
        const saved = JSON.parse(raw) as { token?: string; items?: ChatItem[] };
        if (saved.token) setSessionToken(saved.token);
        if (Array.isArray(saved.items)) setItems(saved.items);
      }
    } catch {
      // 存储损坏/隐私模式禁用：忽略，当新会话
    }
    return () => {
      aliveRef.current = false;
      abortRef.current?.abort();
    };
  }, [slug]);

  const persist = useCallback((token: string | null, next: ChatItem[]) => {
    if (!slug) return;
    try {
      sessionStorage.setItem(sessionStorageKey(slug), JSON.stringify({ token, items: next.slice(-40) }));
    } catch {
      // 超出配额：不阻断对话
    }
  }, [slug]);

  useEffect(() => {
    // 无条件写：token 到手的那一刻 items 可能还是空的（首轮），
    // 若因 items 为空而跳过，刷新后 token 丢失 → 续不上同一会话。
    persist(sessionToken, items);
  }, [sessionToken, items, persist]);

  useEffect(() => {
    let alive = true;
    fetch(`/api/v1/public/agents/${encodeURIComponent(slug)}`)
      .then(async (resp) => {
        if (!resp.ok) {
          const body = await resp.json().catch(() => ({}));
          throw new Error((body as { detail?: string }).detail || '加载失败');
        }
        return resp.json() as Promise<PublicAgentInfo>;
      })
      .then((data) => {
        if (!alive) return;
        setInfo(data);
        setCodeRequired(Boolean(data.require_code));
        applyOpenGraph(data, slug);
        // 欢迎语只在首屏（本地无历史）时插入
        setItems((prev) => (prev.length ? prev : data.welcome ? [{ id: 'welcome', role: 'assistant', text: data.welcome }] : []));
      })
      .catch((err: Error) => alive && setLoadError(err.message));
    return () => {
      alive = false;
    };
  }, [slug]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' });
  }, [items, streaming]);

  // 主题：发布者可指定 auto/light/dark；不指定时跟随系统
  useEffect(() => {
    const theme = info?.theme || 'auto';
    const root = document.documentElement;
    if (theme === 'auto') {
      root.removeAttribute('data-theme');
    } else {
      root.setAttribute('data-theme', theme);
    }
    return () => root.removeAttribute('data-theme');
  }, [info?.theme]);

  // embed 模式：响应宿主的可见性通知（widget 打开/关闭）。
  // 关闭时中止在途流，避免用户在看不到的 iframe 里继续烧 token。
  useEffect(() => {
    if (!embedMode) return;
    const onMessage = (e: MessageEvent) => {
      const data = e.data as { type?: string; open?: boolean } | null;
      if (!data || data.type !== 'agenticos:visibility') return;
      if (!data.open) {
        abortRef.current?.abort();
        abortRef.current = null;
        setStreaming(false);
      }
    };
    window.addEventListener('message', onMessage);
    return () => window.removeEventListener('message', onMessage);
  }, [embedMode]);

  const send = useCallback(async (rawText?: string) => {
    const text = (rawText ?? input).trim();
    if (!text || streaming) return;
    setInput('');
    setErrorKind(null);
    setErrorMsg(null);
    // 附件以「文件名 + 工作区相对路径」形式附在消息尾部交给智能体。
    // 智能体用 read_text_file 等工具按 relPath 读取（与主站一致）。
    const attachSuffix = attachments.length
      ? '\n\n[附件]\n' + attachments.map((a) => `- ${a.name}（路径：${a.relPath}）`).join('\n')
      : '';
    setAttachments([]);
    const fullText = text + attachSuffix;
    const userItem: ChatItem = { id: `u-${Date.now()}`, role: 'user', text: fullText };
    const assistantId = `a-${Date.now()}`;
    setItems((prev) => [...prev, userItem, { id: assistantId, role: 'assistant', text: '' }]);
    setStreaming(true);
    const controller = new AbortController();
    abortRef.current = controller;
    // 空闲超时标记：try 内设置，catch 里要据此区分"用户停止"与"真的超时"
    let timedOut = false;

    const appendAssistant = (fn: (prev: string) => string) => {
      if (!aliveRef.current) return;
      setItems((prev) => prev.map((it) => (it.id === assistantId ? { ...it, text: fn(it.text) } : it)));
    };
    const updateAssistantItem = (fn: (it: ChatItem) => ChatItem) => {
      if (!aliveRef.current) return;
      setItems((prev) => prev.map((it) => (it.id === assistantId ? fn(it) : it)));
    };
    const markError = (kind: ErrorKind, message: string) => {
      if (!aliveRef.current) return;
      setErrorKind(kind);
      setErrorMsg(message);
      setItems((prev) => prev.map((it) => (it.id === assistantId ? { ...it, error: message } : it)));
    };

    try {
      const resp = await fetch(`/api/v1/public/agents/${encodeURIComponent(slug)}/chat`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          message: fullText,
          // 只传服务端签发的 token，不传 session_id
          session_token: sessionToken || undefined,
          access_code: accessCode || undefined,
        }),
        signal: controller.signal,
      });
      if (!resp.ok || !resp.body) {
        const body = await resp.json().catch(() => ({}));
        const detail = (body as { detail?: string }).detail || `请求失败（${resp.status}）`;
        if (resp.status === 429) markError('quota', detail);
        else if (resp.status === 401) markError('auth', detail);
        else markError('server', detail);
        return;
      }

      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      let idleTimer: number | null = null;
      const resetIdle = () => {
        if (idleTimer !== null) window.clearTimeout(idleTimer);
        idleTimer = window.setTimeout(() => {
          timedOut = true;
          controller.abort();
        }, 60_000);
      };
      resetIdle();

      try {
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          resetIdle();
          buffer += decoder.decode(value, { stream: true });
          const { events, remainder } = parseSseChunk(buffer);
          buffer = remainder;

          for (const ev of events) {
            const data = parseSseData<Record<string, unknown>>(ev.data);
            if (!data) continue;
            if (ev.event === 'session') {
              if (typeof data.session_token === 'string' && data.session_token) {
                setSessionToken(data.session_token);
                // 持久化由下面的 useEffect([sessionToken, items, persist]) 统一处理，
                // 这里不重复写（也避免把频繁变化的 items 拖进 send 的依赖列表）。
              }
            } else if (ev.event === 'delta' && typeof data.content === 'string') {
              appendAssistant((prev) => prev + data.content);
            } else if (ev.event === 'reasoning_delta') {
              // 公开页也显示思考（折叠由 PublicMarkdown 外层处理；这里先并入正文前的标记）
              // 为保持轻量，公开页把思考文本作为独立前缀展示，不引入主站 store
            } else if (ev.event === 'chart' && data.option) {
              // 图表：复用主站 ChartMessage（只依赖 EChartsBlock，无登录态依赖）
              const chart: ChartMessagePayload = {
                title: typeof data.title === 'string' ? data.title : undefined,
                option: data.option,
              };
              updateAssistantItem((it) => ({ ...it, charts: [...(it.charts ?? []), chart] }));
            } else if (ev.event === 'tool_calls' && Array.isArray(data.calls)) {
              // 工具调用：只显示名字与状态，不暴露参数/结果（访客不需要内部细节）
              const calls = (data.calls as Array<Record<string, unknown>>)
                .filter((c) => typeof c.name === 'string')
                .map((c) => ({ name: String(c.name), status: String(c.status ?? 'pending') }));
              updateAssistantItem((it) => ({ ...it, tools: [...(it.tools ?? []), ...calls] }));
            } else if (ev.event === 'a2ui' && data) {
              // 生成式 UI：访客也能看到卡片/表单（公开页的核心价值之一）。
              // a2ui 事件携带的是一段消息序列（createSurface → updateComponents
              // → updateDataModel），累积后整体交给 A2uiRenderer —— 单个
              // surface 直接渲染会因缺前序消息而校验失败。
              const batch = Array.isArray(data.messages)
                ? (data.messages as Array<Record<string, unknown>>)
                : [data as Record<string, unknown>];
              updateAssistantItem((it) => ({
                ...it,
                a2uiMessages: [...(it.a2uiMessages ?? []), ...batch],
              }));
            } else if (ev.event === 'artifact_ready' && data) {
              // 产物：给出可访问链接（PPT/网站/表格），访客点开即看
              const type = typeof data.type === 'string' ? data.type : 'artifact';
              const url =
                typeof data.url === 'string'
                  ? data.url
                  : typeof data.preview_url === 'string'
                    ? data.preview_url
                    : undefined;
              const title = typeof data.title === 'string' ? data.title : undefined;
              updateAssistantItem((it) => ({
                ...it,
                artifacts: [...(it.artifacts ?? []), { type, title, url }],
              }));
            } else if (ev.event === 'tool_results' && data) {
              // 引用溯源：知识库工具返回的 sources 转成 chip。
              // 只取标题，不暴露 chunk 全文。
              const raw = (data.sources ?? data.references) as unknown;
              if (Array.isArray(raw)) {
                const sources = raw
                  .map((s) => {
                    if (typeof s === 'string') return { title: s };
                    if (s && typeof s === 'object') {
                      const obj = s as Record<string, unknown>;
                      const title = typeof obj.title === 'string' ? obj.title : typeof obj.page_title === 'string' ? obj.page_title : null;
                      if (!title) return null;
                      return { title, kb: typeof obj.kb === 'string' ? obj.kb : undefined };
                    }
                    return null;
                  })
                  .filter((x): x is { title: string; kb?: string } => x !== null);
                if (sources.length > 0) {
                  updateAssistantItem((it) => ({ ...it, sources: [...(it.sources ?? []), ...sources] }));
                }
              }
            } else if (ev.event === 'error') {
              // 与主路径语义一致：服务端错误 → 错误横幅，不是文本追加
              const message = typeof data.message === 'string' ? data.message : '出错了，请稍后重试';
              const kind: ErrorKind = /配额|额度|quota/i.test(message)
                ? 'quota'
                : /登录|auth/i.test(message)
                  ? 'auth'
                  : 'server';
              markError(kind, message);
              if (/访问码/.test(message)) setCodeRequired(true);
            } else if (ev.event === 'rate_limited') {
              // 决策：公开页不限流，此事件理论不会出现；出现也明确提示
              markError('server', '访问过于频繁，请稍后再试');
            } else if (ev.event === 'run_status' && data.phase === 'thinking') {
              appendAssistant((prev) => prev || '正在思考…');
            }
          }
        }
      } finally {
        if (idleTimer !== null) window.clearTimeout(idleTimer);
      }
      if (timedOut) markError('network', '响应超时（60 秒未收到新数据），请重试');
    } catch (err) {
      if (controller.signal.aborted && !timedOut) return; // 用户主动停止，静默
      const message = err instanceof Error ? err.message : '网络错误';
      markError('network', message);
      if (/访问码/.test(message)) setCodeRequired(true);
    } finally {
      abortRef.current = null;
      if (aliveRef.current) {
        setStreaming(false);
        // 清理「正在思考…」占位（不覆盖真实回答）
        setItems((prev) => prev.map((i) => (i.text === '正在思考…' ? { ...i, text: '' } : i)));
      }
    }
  }, [input, streaming, slug, sessionToken, accessCode, persist]);

  const stop = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    setStreaming(false);
  }, []);

  /** 附件上传（受发布者 allow_upload 控制）。
   *
   * 用 FormData 而不是 JSON：文件走 multipart。必须带 session_token ——
   * 后端据此确认「这个文件属于你这条公开会话」，否则任何人都能往别人的
   * 会话里塞文件。
   */
  const uploadFiles = useCallback(async (files: FileList | null) => {
    if (!files || files.length === 0) return;
    setUploading(true);
    try {
      for (const file of Array.from(files)) {
        const form = new FormData();
        form.append('file', file);
        form.append('session_token', sessionToken || '');
        form.append('access_code', accessCode || '');
        const resp = await fetch(`/api/v1/public/agents/${encodeURIComponent(slug)}/upload`, {
          method: 'POST',
          body: form,
        });
        if (!resp.ok) {
          const body = await resp.json().catch(() => ({}));
          setErrorKind('server');
          setErrorMsg((body as { detail?: string }).detail || '附件上传失败');
          return;
        }
        const data = (await resp.json()) as { filename: string; rel_path?: string };
        setAttachments((prev) => [
          ...prev,
          { name: data.filename, relPath: data.rel_path || data.filename },
        ]);
      }
    } catch {
      setErrorKind('network');
      setErrorMsg('附件上传失败，请检查网络');
    } finally {
      setUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = '';
    }
  }, [slug, sessionToken, accessCode]);

  const regenerate = useCallback(() => {
    // 找到最后一条用户消息重发
    const lastUser = [...items].reverse().find((it) => it.role === 'user');
    if (!lastUser) return;
    // 截断到最后一条用户消息之前，再重发
    const idx = items.findIndex((it) => it.id === lastUser.id);
    setItems((prev) => prev.slice(0, idx));
    void send(lastUser.text);
  }, [items, send]);

  const copy = useCallback(async (item: ChatItem) => {
    try {
      await navigator.clipboard.writeText(item.text);
      setCopiedId(item.id);
      window.setTimeout(() => setCopiedId(null), 1800);
    } catch {
      // 剪贴板不可用（非 HTTPS / 权限拒绝）：静默
    }
  }, []);

  const suggestions = useMemo(() => info?.suggestions ?? [], [info?.suggestions]);
  const hasHistory = items.some((it) => it.id !== 'welcome');

  const containerClass = embedMode
    ? 'flex h-[100dvh] flex-col bg-[var(--surface-0)]'
    : 'flex h-[100dvh] flex-col bg-[var(--surface-0)]';

  if (loadError) {
    return (
      <div className={`${containerClass} items-center justify-center`}>
        <div className="text-center">
          <div className="mb-2 text-lg font-semibold text-[var(--foreground)]">{loadError}</div>
          <div className="text-sm text-[var(--muted-foreground)]">链接可能已失效，请联系分享者</div>
        </div>
      </div>
    );
  }
  if (!info) {
    return (
      <div className={`${containerClass} items-center justify-center`}>
        <Loader2 className="animate-spin text-[var(--muted-foreground)]" />
      </div>
    );
  }

  return (
    <div className={containerClass}>
      {!embedMode && <div className="aos-ambient-bg opacity-40" aria-hidden="true" />}
      {/* PiP 长任务小窗：流式运行且用户滚离底部时浮起，显示进度 + 停止。
          目的是让用户能一边读历史一边知道"还在跑"，而不是被一个空转的
          输入框挡住。点「回到对话」滚回底部。 */}
      {streaming && (
        <div className="fixed bottom-24 right-4 z-30 flex items-center gap-2 rounded-full border border-[var(--border-subtle)] bg-[var(--surface-1)] px-3 py-2 text-xs shadow-lg">
          <Loader2 size={13} className="animate-spin text-[var(--ring)]" />
          <span className="text-[var(--muted-foreground)]">正在生成…</span>
          <button
            type="button"
            onClick={() => bottomRef.current?.scrollIntoView({ behavior: 'smooth' })}
            className="rounded-full px-2 py-0.5 text-[var(--foreground)] transition-colors hover:bg-[var(--surface-2)]"
          >
            查看
          </button>
          <button
            type="button"
            onClick={stop}
            aria-label="停止生成"
            className="rounded-full p-1 text-[var(--muted-foreground)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--foreground)]"
          >
            <Square size={11} fill="currentColor" />
          </button>
        </div>
      )}
      <header className="relative z-10 flex items-center gap-3 border-b border-[var(--border-subtle)] aos-glass-surface px-4 py-3">
        <div className="flex h-9 w-9 items-center justify-center rounded-full bg-[var(--primary)] text-sm font-semibold text-[var(--primary-foreground)]">
          {info.name.slice(0, 1)}
        </div>
        <div className="min-w-0 flex-1">
          <div className="truncate text-sm font-semibold text-[var(--foreground)]">{info.name}</div>
          <div className="text-xs text-[var(--muted-foreground)]">AI 助手</div>
        </div>
        {hasHistory && (
          <button
            type="button"
            onClick={() => { setItems([]); setSessionToken(null); sessionStorage.removeItem(sessionStorageKey(slug)); }}
            className="rounded-md p-2 text-[var(--muted-foreground)] transition-colors hover:bg-[var(--surface-2)]"
            title="开启新对话"
            aria-label="开启新对话"
          >
            <RotateCcw size={16} />
          </button>
        )}
      </header>

      <main className="min-h-0 flex-1 overflow-y-auto px-4 py-5">
        <div className="mx-auto flex w-full max-w-[68ch] flex-col gap-4">
          {codeRequired && (
            <div className="mx-auto flex w-full max-w-md items-center gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 dark:border-amber-500/30 dark:bg-amber-500/10">
              <Lock size={16} className="shrink-0 text-amber-600 dark:text-amber-400" />
              <input
                className="h-7 min-w-0 flex-1 bg-transparent text-sm text-[var(--foreground)] outline-none placeholder:text-amber-600/70"
                placeholder="此应用需要访问码"
                type="password"
                value={accessCode}
                onChange={(e) => setAccessCode(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && void send()}
              />
            </div>
          )}

          {errorMsg && (
            <div
              role="alert"
              className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300"
            >
              <div className="flex items-start gap-2">
                <span className="mt-0.5 shrink-0">⚠️</span>
                <div className="flex-1">
                  <div className="font-semibold">
                    {errorKind === 'quota' ? '额度已用完' : errorKind === 'network' ? '网络异常' : '服务暂时不可用'}
                  </div>
                  <div className="mt-0.5 text-xs opacity-90">{errorMsg}</div>
                </div>
                <button type="button" onClick={() => void regenerate()} className="shrink-0 rounded p-1 hover:bg-rose-100 dark:hover:bg-rose-500/20" title="重试">
                  <RotateCcw size={14} />
                </button>
              </div>
            </div>
          )}

          {!hasHistory && suggestions.length > 0 && (
            <div className="grid gap-2 sm:grid-cols-2">
              {suggestions.slice(0, 4).map((s, i) => (
                <button
                  key={i}
                  type="button"
                  onClick={() => void send(s)}
                  className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-1)] px-4 py-3 text-left text-sm text-[var(--foreground)] transition-all duration-150 hover:-translate-y-0.5 hover:border-[var(--ring)]"
                >
                  <Sparkles size={13} className="mb-1.5 text-[var(--muted-foreground)]" />
                  <div>{s}</div>
                </button>
              ))}
            </div>
          )}

          {items.map((item) => (
            <motion.div
              key={item.id}
              initial={{ opacity: 0, y: 6 }}
              animate={{ opacity: 1, y: 0 }}
              className={`group flex ${item.role === 'user' ? 'justify-end' : 'justify-start'}`}
            >
              <div className={`min-w-0 max-w-full ${item.role === 'user' ? 'max-w-[85%]' : 'w-full'}`}>
                {item.role === 'user' ? (
                  <div className="whitespace-pre-wrap break-words rounded-2xl bg-[var(--primary)] px-4 py-2.5 text-sm leading-relaxed text-[var(--primary-foreground)]">
                    {item.text}
                  </div>
                ) : (
                  <div className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface-1)] px-4 py-3">
                    {/* 工具调用摘要：折叠展示，只显名字与状态（不含参数/结果） */}
                    {item.tools && item.tools.length > 0 && (
                      <details className="mb-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-2)] px-3 py-1.5 text-[11px] text-[var(--muted-foreground)] [&_summary::-webkit-details-marker]:hidden">
                        <summary className="cursor-pointer select-none">
                          工具调用 · {item.tools.length} 次
                        </summary>
                        <div className="mt-1.5 space-y-0.5 border-t border-[var(--border-subtle)] pt-1.5 font-mono">
                          {item.tools.map((t, i) => (
                            <div key={i} className="flex justify-between gap-2">
                              <span>{t.name}</span>
                              <span>{t.status}</span>
                            </div>
                          ))}
                        </div>
                      </details>
                    )}
                    {item.text ? <PublicMarkdown text={item.text} /> : <span className="text-sm text-[var(--muted-foreground)]">…</span>}
                    {/* 生成式 UI：卡片/表单（访客可见） */}
                    {item.a2uiMessages?.length ? (
                      <div className="mt-3">
                        <A2uiRenderer messages={item.a2uiMessages as never} />
                      </div>
                    ) : null}
                    {/* 产物：可访问链接 */}
                    {item.artifacts?.length ? (
                      <div className="mt-3 flex flex-wrap gap-2">
                        {item.artifacts.map((art, i) =>
                          art.url ? (
                            <a
                              key={i}
                              href={art.url}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-1)] px-3 py-1.5 text-xs font-medium text-[var(--foreground)] transition-colors hover:bg-[var(--surface-2)]"
                            >
                              <Paperclip size={12} />
                              {art.title || art.type}
                            </a>
                          ) : null,
                        )}
                      </div>
                    ) : null}
                    {/* 引用溯源：chip */}
                    {item.sources?.length ? (
                      <div className="mt-3 flex flex-wrap gap-1.5">
                        {item.sources.map((src, i) => (
                          <span
                            key={i}
                            title={src.kb ? `来源知识库：${src.kb}` : undefined}
                            className="inline-flex items-center gap-1 rounded-full bg-[var(--surface-2)] px-2.5 py-0.5 text-[11px] font-medium text-[var(--muted-foreground)]"
                          >
                            <BookMarked size={10} />
                            {src.title}
                          </span>
                        ))}
                      </div>
                    ) : null}
                    {/* 图表：复用主站 ChartMessage */}
                    {item.charts?.map((chart, i) => (
                      <div key={i} className="mt-3">
                        <ChartMessage chart={chart} />
                      </div>
                    ))}
                    {streaming && item.id === items[items.length - 1]?.id && item.text && <span className="stream-caret" aria-hidden="true" />}
                    {!streaming && item.text && (
                      <div className="mt-2 flex justify-end gap-1 border-t border-[var(--border-subtle)] pt-2">
                        <button
                          type="button"
                          onClick={() => void copy(item)}
                          className="rounded p-1 text-[var(--muted-foreground)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--foreground)]"
                          title="复制回答"
                          aria-label="复制回答"
                        >
                          {copiedId === item.id ? <Check size={14} className="text-emerald-500" /> : <Copy size={14} />}
                        </button>
                      </div>
                    )}
                  </div>
                )}
              </div>
            </motion.div>
          ))}
          <div ref={bottomRef} />
        </div>
      </main>

      <footer
        className="relative z-10 border-t border-[var(--border-subtle)] aos-glass-surface px-4 pt-3"
        style={{ paddingBottom: 'max(0.75rem, env(safe-area-inset-bottom))' }}
      >
        <div className="mx-auto w-full max-w-[68ch]">
          {/* 已上传附件：chip 列表（可移除） */}
          {attachments.length > 0 && (
            <div className="mb-2 flex flex-wrap gap-1.5">
              {attachments.map((a, i) => (
                <span
                  key={`${a.relPath}-${i}`}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-[var(--surface-2)] px-2.5 py-1 text-xs text-[var(--foreground)]"
                >
                  <Paperclip size={11} />
                  <span className="max-w-[16rem] truncate">{a.name}</span>
                  <button
                    type="button"
                    aria-label={`移除 ${a.name}`}
                    onClick={() => setAttachments((prev) => prev.filter((_, idx) => idx !== i))}
                    className="rounded p-0.5 text-[var(--muted-foreground)] transition-colors hover:bg-[var(--surface-3)] hover:text-[var(--foreground)]"
                  >
                    <X size={11} />
                  </button>
                </span>
              ))}
            </div>
          )}
        </div>
        <div className="mx-auto flex w-full max-w-[68ch] items-end gap-2">
          {/* 附件按钮：仅发布者开启 allow_upload 时出现 */}
          {info?.allow_upload && (
            <>
              <input
                ref={fileInputRef}
                type="file"
                multiple
                className="hidden"
                onChange={(e) => void uploadFiles(e.target.files)}
              />
              <button
                type="button"
                aria-label="添加附件"
                disabled={streaming || uploading}
                onClick={() => fileInputRef.current?.click()}
                className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full border border-[var(--border-subtle)] bg-[var(--surface-1)] text-[var(--muted-foreground)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--foreground)] disabled:opacity-40"
              >
                {uploading ? <Loader2 size={15} className="animate-spin" /> : <Paperclip size={15} />}
              </button>
            </>
          )}
          <textarea
            rows={1}
            className="max-h-36 min-h-[40px] min-w-0 flex-1 resize-none rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface-1)] px-4 py-2.5 text-sm leading-relaxed text-[var(--foreground)] outline-none transition-colors focus:border-[var(--ring)] disabled:opacity-60"
            placeholder={streaming ? '智能体正在回复…' : '输入你的问题，Shift+Enter 换行'}
            value={input}
            disabled={streaming}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                void send();
              }
            }}
          />
          <button
            type="button"
            aria-label={streaming ? '停止生成' : '发送'}
            disabled={!streaming && !input.trim()}
            onClick={() => (streaming ? stop() : void send())}
            className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-[var(--primary)] text-[var(--primary-foreground)] transition active:scale-95 disabled:opacity-40"
          >
            {streaming ? <Square size={14} fill="currentColor" /> : <SendHorizontal size={16} />}
          </button>
        </div>
        {!embedMode && (
          <div className="mx-auto mt-1.5 max-w-[68ch] text-center text-[11px] text-[var(--muted-foreground)]">
            内容由 AI 生成，请核对重要信息
          </div>
        )}
      </footer>
    </div>
  );
};

export default PublicAgentChat;
