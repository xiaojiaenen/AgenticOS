/**
 * A2UI 渲染器 —— 把智能体生成的声明式 UI 渲染成原生 React 组件。
 *
 * 为什么引入 A2UI：现在智能体只能回文本或固定几种产物（PPT / 网站 / 表格）。
 * 用户问「给我一个筛选表单」「画个对比表」，只能靠模型输出 Markdown 或
 * HTML —— 前者没有交互，后者是执行代码，安全边界差。
 *
 * A2UI 的取舍正好补这一块：智能体发的是**声明式组件描述**（JSON），
 * 客户端用自己受控的组件库渲染。没有任意代码执行，组件集合由我们决定。
 *
 * 协议版本：v0.9（当前 stable）。v1.0 还是 candidate，等它稳定再迁。
 *
 * 样式说明（踩过的坑）：
 * A2UI 不是 Shadow DOM，但**必须调用 injectStyles()** 注入它的结构样式
 * 与组件样式，否则渲染出来是"裸 HTML"—— 没有卡片描边、没有间距、
 * 按钮没有任何外观。之前漏了这一步，界面看起来跟项目风格完全脱节。
 * 配色/圆角/字体由宿主用 CSS 变量覆盖，见 styles/a2ui-theme.css。
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import { MessageProcessor } from '@a2ui/web_core/v0_9';
import { basicCatalog } from '@a2ui/web_core/v0_9/basic_catalog';
import { A2uiSurface } from '@a2ui/react/v0_9';
import { injectStyles } from '@a2ui/react/styles';
import { AlertCircle, Loader2 } from 'lucide-react';
import {
  applyDataModel,
  snapshotDataModel,
  watchDataModel,
  type DataModelSnapshot,
} from './a2uiDataBinding';
import {
  A2uiDisplayFrame,
  readDisplayMode,
  type A2uiDisplayMode,
} from './A2uiDisplayFrame';
import {
  flushA2uiState,
  loadA2uiState,
  saveA2uiState,
} from './a2uiStatePersistence';

/** 一条 A2UI 消息。结构由协议定义，这里只约束外层判别字段。 */
export type A2uiMessage = Record<string, unknown>;

export interface A2uiRendererProps {
  /** 智能体下发的消息序列（createSurface → updateComponents → updateDataModel） */
  messages: A2uiMessage[];
  /** 用户点击组件触发的动作，回传给智能体 */
  onAction?: (action: Record<string, unknown>) => void;
  /** 数据模型变化（表单输入等），上层可据此做"跟随刷新"研判 */
  onDataChange?: (data: DataModelSnapshot, surfaceId?: string) => void;
  className?: string;
  /**
   * 强制展示模式（覆盖后端下发的 `createSurface.display`）。
   *
   * 用途：上层按上下文决定容器 —— 例如侧栏窄屏时把 `carousel` 降级为
   * `inline`，或"在新面板打开"时强制 `fullscreen`。
   * 不传则完全听后端的。
   */
  displayMode?: A2uiDisplayMode;
  /** `pip` 模式的关闭回调 */
  onDismiss?: () => void;
  /**
   * 会话 id —— widget 状态持久化的作用域之一（§7.4）。
   *
   * 不传则不持久化（保持纯受控行为）。传了之后：
   * 表单里填的值会在刷新/切换会话后恢复。
   */
  sessionId?: string | null;
}

/**
 * 清洗组件树：剔除不合规组件，把它们的引用一并摘掉。
 *
 * 服务端已做字段修补和白名单剔除，但模型输出是最不可控的一环 ——
 * 缺必填字段、id 引用断裂都会让整个 surface 校验失败。这里逐组件
 * 丢弃问题块，保证「坏一个组件」不等于「整屏报废」。
 */
const DROP_LOG: string[] = [];

function dropIfBroken(comp: Record<string, unknown>): boolean {
  const name = comp.component;
  if (typeof name !== 'string') return true;
  // 必填字段（与服务端 catalog 的 required 保持一致）
  const REQUIRED: Record<string, string[]> = {
    Text: ['text'],
    Column: ['children'],
    Row: ['children'],
    List: ['children'],
    Card: ['child'],
    Button: ['child', 'action'],
    TextField: ['label'],
    CheckBox: ['label'],
    ChoicePicker: ['options', 'value'],
    Slider: ['max', 'value'],
    DateTimeInput: ['value'],
    Tabs: ['tabs'],
    Modal: ['trigger', 'content'],
    Image: ['url'],
    Icon: ['name'],
    Video: ['url'],
    AudioPlayer: ['url'],
    Divider: [],
  };
  const need = REQUIRED[name];
  if (!need) return true; // 未知组件
  for (const field of need) {
    const v = comp[field];
    if (v === undefined || v === null || v === '') return true;
  }
  return false;
}

export function sanitizeMessages(messages: A2uiMessage[]): A2uiMessage[] {
  DROP_LOG.length = 0;
  return messages
    // 图表消息不是 A2UI 操作（它由 ChartMessage 单独渲染）。
    // 混进 MessageProcessor 会抛 "must contain exactly one update
    // action"，导致整块界面降级成错误提示 —— 必须先剔掉。
    .filter((msg) => !(msg && typeof msg === 'object' && 'chart' in msg))
    .map((msg) => {
    const upd = (msg as Record<string, unknown>).updateComponents as
      | { surfaceId?: string; components?: Record<string, unknown>[] }
      | undefined;
    if (!upd || !Array.isArray(upd.components)) return msg;

    const kept = upd.components.filter((c) => {
      if (typeof c !== 'object' || c === null) return false;
      const broken = dropIfBroken(c);
      if (broken) DROP_LOG.push(String((c as Record<string, unknown>).id ?? '?'));
      return !broken;
    });
    const keptIds = new Set(kept.map((c) => c.id));
    // 摘掉指向被丢弃组件的引用，否则悬空引用同样会让 surface 失败
    const cleaned = kept.map((c) => {
      const copy: Record<string, unknown> = { ...c };
      if (Array.isArray(copy.children)) {
        copy.children = (copy.children as string[]).filter((x) => keptIds.has(x));
      }
      if (typeof copy.child === 'string' && !keptIds.has(copy.child)) {
        delete copy.child;
      }
      if (Array.isArray(copy.tabs)) {
        copy.tabs = (copy.tabs as Record<string, unknown>[]).map((t) => ({
          ...t,
          content: keptIds.has(String(t?.content)) ? t?.content : undefined,
        }));
      }
      return copy;
    });
    return { ...msg, updateComponents: { ...upd, components: cleaned } };
  });
}

/**
 * A2UI 消息渲染器。
 *
 * 设计要点：
 * - **消息是流式的**：智能体可能先 createSurface，再逐批 updateComponents。
 *   这里用 useMemo 按 messages 的引用重建 processor —— 消息数很少（通常
 *   < 20 条），重建成本远低于维护增量合并的复杂度。
 * - **动作回传**：用户点击 Button 等交互组件时，A2UI 会调 actionHandler。
 *   我们把动作交给上层，由上层决定是否发给智能体（通常是发一条新消息）。
 * - **渲染失败不炸整个对话**：A2UI 消息来自模型，格式可能不合规。捕获异常
 *   后降级成一条错误提示，而不是让整条消息流崩掉。
 */
export function A2uiRenderer({
  messages,
  onAction,
  onDataChange,
  className,
  displayMode,
  onDismiss,
  sessionId,
}: A2uiRendererProps) {
  const [error, setError] = useState<string | null>(null);
  const [surfaces, setSurfaces] = useState<unknown[]>([]);

  // 展示模式（§7.3）：后端在 `createSurface.display` 下发；
  // `displayMode` prop 可覆盖（上层按上下文决定容器）。
  const resolvedMode = displayMode ?? readDisplayMode(messages);

  // 注入 A2UI 的结构与组件样式。injectStyles 是幂等的（内部判重），
  // 多次挂载不会重复插入；不做这一步，组件会以裸 HTML 呈现。
  useEffect(() => {
    injectStyles();
  }, []);

  // 用消息内容的 JSON 作为依赖：上层可能每次 render 都传新数组引用，
  // 直接依赖引用会导致无限重建。
  const messagesKey = useMemo(() => {
    try {
      return JSON.stringify(messages);
    } catch {
      return '';
    }
  }, [messages]);

  const processor = useMemo(() => {
    if (!messagesKey) return null;
    try {
      const parsed: A2uiMessage[] = JSON.parse(messagesKey);
      const p = new MessageProcessor([basicCatalog], (action) => {
        onAction?.(action as Record<string, unknown>);
      });
      // 逐组件容错：单个组件不合规时只丢这一块，而不是整屏报废。
      // 服务端已经做了字段修补与白名单剔除，这里是最外层兜底 ——
      // 任何漏网的非法字段都不该让用户看到「界面渲染失败」。
      p.processMessages(sanitizeMessages(parsed) as never);
      return p;
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
      return null;
    }
    // onAction 变化不该重建 processor（会丢失已渲染的 surface）
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [messagesKey]);

  useEffect(() => {
    if (!processor) {
      setSurfaces([]);
      return;
    }
    const sync = () => {
      setSurfaces(Array.from(processor.model.surfacesMap.values()));
    };
    sync();
    const created = processor.onSurfaceCreated(sync);
    const deleted = processor.onSurfaceDeleted(sync);
    return () => {
      created.unsubscribe();
      deleted.unsubscribe();
    };
  }, [processor]);

  // 订阅每个 surface 的数据模型：用户改表单值时上报给上层。
  // A2UI 的 DataModel 提供 subscribe，组件输入会写进模型并冒泡到这里。
  useEffect(() => {
    if (!processor || !onDataChange) return;
    const disposers: Array<() => void> = [];
    for (const surface of surfaces as Array<{ id?: string }>) {
      if (!surface?.id) continue;
      try {
        const surf = processor.getSurface(surface.id) as
          | { dataModel?: unknown }
          | undefined;
        const dm = surf?.dataModel as Parameters<typeof watchDataModel>[0];
        if (!dm) continue;
        const sid = surface.id;
        disposers.push(
          watchDataModel(dm, (snap) => {
            onDataChange?.(snap, sid);
            // widget 状态持久化（§7.4）：节流 500ms 落 localStorage，
            // 刷新/切会话后能恢复用户填的值。
            saveA2uiState(sessionId, sid, snap);
          }),
        );
      } catch {
        /* 单个 surface 订阅失败不影响其余 */
      }
    }
    return () => {
      for (const dispose of disposers) dispose();
    };
  }, [processor, surfaces, onDataChange, sessionId]);

  // 恢复持久化的 widget 状态（§7.4）：
  //
  // 必须在**组件树建立之后、用户交互之前**跑一次。时机很关键：
  // - 太早（surface 还没 createSurface）→ dataModel 不存在，写了丢
  // - 太晚（用户已经改过值）→ 会用存档覆盖用户的当前输入
  //
  // 这里挂在 `surfaces` 变化时，且只在**首次**恢复（restoredRef 去重）
  // —— 否则每轮后端 updateDataModel 都会把用户输入重置回存档值。
  const restoredRef = useRef<Set<string>>(new Set());
  useEffect(() => {
    if (!processor || !sessionId) return;
    for (const surface of surfaces as Array<{ id?: string }>) {
      if (!surface?.id) continue;
      if (restoredRef.current.has(surface.id)) continue;
      const saved = loadA2uiState(sessionId, surface.id);
      if (!saved) {
        // 没有存档也标记已处理 —— 避免后续 surfaces 变化时反复查
        restoredRef.current.add(surface.id);
        continue;
      }
      try {
        const surf = processor.getSurface(surface.id) as
          | { dataModel?: unknown }
          | undefined;
        const dm = surf?.dataModel as Parameters<typeof applyDataModel>[0];
        if (!dm) continue;
        applyDataModel(dm, saved);
        restoredRef.current.add(surface.id);
      } catch {
        /* 恢复失败不影响渲染，用户重新填即可 */
      }
    }
  }, [processor, surfaces, sessionId]);

  // 页面卸载/切换会话前立即落盘，避免节流窗口内的输入丢失
  useEffect(() => {
    const onUnload = () => flushA2uiState();
    window.addEventListener('beforeunload', onUnload);
    return () => {
      window.removeEventListener('beforeunload', onUnload);
      flushA2uiState();
    };
  }, []);

  // 智能体下发的新数据（updateDataModel）写回模型，触发组件局部刷新。
  // 这是"筛选变了表格跟着变"的关键：不重渲染整块界面，只更新绑定值。
  const lastDataRef = useRef<string>('');
  useEffect(() => {
    if (!processor) return;
    for (const surface of surfaces as Array<{ id?: string }>) {
      if (!surface?.id) continue;
      try {
        const surf = processor.getSurface(surface.id) as
          | { dataModel?: unknown }
          | undefined;
        const dm = surf?.dataModel as Parameters<typeof applyDataModel>[0];
        if (!dm) continue;
        const snap = snapshotDataModel(dm);
        const key = `${surface.id}:${JSON.stringify(snap)}`;
        if (key === lastDataRef.current) continue;
        lastDataRef.current = key;
        applyDataModel(dm, snap);
      } catch {
        /* 回写失败只影响这次刷新 */
      }
    }
  }, [processor, surfaces]);

  if (error) {
    return (
      <div
        role="alert"
        className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs font-medium text-amber-800 dark:border-amber-500/40 dark:bg-amber-500/10 dark:text-amber-200"
      >
        <AlertCircle size={14} className="mt-0.5 shrink-0" />
        <span className="min-w-0 break-words">
          界面渲染失败：{error}
          <span className="mt-0.5 block opacity-75">
            这是智能体下发的界面描述格式不对，不影响对话本身。
          </span>
        </span>
      </div>
    );
  }

  if (!processor) {
    return (
      <div className="flex items-center gap-2 py-2 text-xs text-[var(--muted-foreground)]">
        <Loader2 size={13} className="animate-spin" />
        正在准备界面…
      </div>
    );
  }

  if (surfaces.length === 0) {
    return null;
  }

  return (
    <A2uiDisplayFrame
      mode={resolvedMode}
      onDismiss={onDismiss}
      className={className ?? 'a2ui-container space-y-3'}
    >
      {surfaces.map((surface) => (
        <A2uiSurface key={(surface as { id: string }).id} surface={surface as never} />
      ))}
    </A2uiDisplayFrame>
  );
}
