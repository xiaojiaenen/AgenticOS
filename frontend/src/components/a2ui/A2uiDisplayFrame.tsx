/**
 * A2UI 展示模式容器（§7.3）。
 *
 * ## 为什么需要
 *
 * A2UI 协议只规定「画什么」，不规定「画在哪」。只有 inline（消息内嵌）时：
 * - 4–8 项并列候选 → 消息被拉得很长，用户要滚很久
 * - 复杂表单/仪表盘 → 挤在气泡里，字段全被压扁
 * - 生成过程中的预览 → 用户滚上去就看不到了
 *
 * 后端在 `createSurface.display` 里下发模式（应用层扩展，不属于 A2UI
 * 协议），这里按模式选容器。
 *
 * ## 四种模式
 *
 * | 模式 | 容器 | 适用 |
 * |---|---|---|
 * | `inline` | 消息内嵌（默认） | 2–4 张卡的小结 |
 * | `carousel` | 横向滑动卡片流 | 4–8 项并列候选 |
 * | `fullscreen` | 侧栏/整屏浮层 | 复杂表单、仪表盘、多标签页 |
 * | `pip` | 右下角悬浮小窗 | 生成过程中的持续可见面板 |
 *
 * ## 未知模式的处理
 *
 * 退化为 `inline`。后端加新模式不会让旧前端白屏 —— 这是向前兼容的
 * 硬要求（前后端独立部署）。
 */
import { useEffect, useState } from 'react';
import { Maximize2, Minimize2, X } from 'lucide-react';
import { cn } from '../../lib/utils';

export type A2uiDisplayMode = 'inline' | 'carousel' | 'fullscreen' | 'pip';

const KNOWN_MODES: ReadonlySet<string> = new Set([
  'inline',
  'carousel',
  'fullscreen',
  'pip',
]);

/** 归一化：不认识的值退化为 inline（向前兼容）。 */
export function normalizeDisplayMode(raw: unknown): A2uiDisplayMode {
  if (typeof raw !== 'string') return 'inline';
  // 大小写容错：模型可能写 `Carousel` / `FULLSCREEN`
  const lowered = raw.trim().toLowerCase();
  return KNOWN_MODES.has(lowered) ? (lowered as A2uiDisplayMode) : 'inline';
}

/**
 * 从消息序列里取展示模式。
 *
 * 只看 `createSurface`（模式是 surface 的属性），取**第一个** surface 的
 * 模式 —— 一份消息序列通常只描述一个界面；多 surface 时按首个的容器走，
 * 避免同一块区域出现两种布局语义。
 */
export function readDisplayMode(messages: unknown[]): A2uiDisplayMode {
  for (const msg of messages) {
    if (!msg || typeof msg !== 'object') continue;
    const create = (msg as Record<string, unknown>).createSurface;
    if (!create || typeof create !== 'object') continue;
    return normalizeDisplayMode((create as Record<string, unknown>).display);
  }
  return 'inline';
}

interface Props {
  mode: A2uiDisplayMode;
  children: React.ReactNode;
  /** fullscreen / pip 的关闭回调；inline / carousel 不需要 */
  onDismiss?: () => void;
  className?: string;
}

/**
 * 按模式包裹内容。
 *
 * 注意：这个组件**不做任何 A2UI 相关处理**，纯粹是容器。
 * 渲染逻辑仍在 `A2uiRenderer`，两者职责分离便于单独测试。
 */
export function A2uiDisplayFrame({ mode, children, onDismiss, className }: Props) {
  const [expanded, setExpanded] = useState(false);

  // fullscreen 打开时锁背景滚动，关闭时恢复
  useEffect(() => {
    if (mode !== 'fullscreen' || !expanded) return;
    const prev = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => {
      document.body.style.overflow = prev;
    };
  }, [mode, expanded]);

  if (mode === 'carousel') {
    return (
      <div
        className={cn(
          // 横向滑动：`snap-x` 让卡片停靠，`overscroll-x-contain` 防止
          // 滑动到边缘时把整页一起拖动
          'flex snap-x snap-mandatory gap-3 overflow-x-auto overscroll-x-contain pb-2',
          // 细滚动条（WebKit）+ 隐藏 Firefox 默认粗条
          '[scrollbar-width:thin] [&::-webkit-scrollbar]:h-1.5',
          '[&::-webkit-scrollbar-thumb]:rounded-full [&::-webkit-scrollbar-thumb]:bg-[var(--border-medium)]',
          '[&>*]:min-w-[min(18rem,80%)] [&>*]:shrink-0 [&>*]:snap-start',
          className,
        )}
        role="region"
        aria-label="卡片列表，可横向滑动"
      >
        {children}
      </div>
    );
  }

  if (mode === 'fullscreen') {
    return (
      <>
        <div className={cn('relative', className)}>
          <button
            type="button"
            onClick={() => setExpanded(true)}
            className={cn(
              'absolute right-2 top-2 z-10 inline-flex items-center gap-1 rounded-md px-2 py-1',
              'border border-[var(--border-subtle)] bg-[var(--surface-1)] text-[11px]',
              'text-[var(--muted-foreground)] transition-colors hover:text-[var(--foreground)]',
              'focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-[var(--ring-halo)]',
            )}
            aria-label="全屏查看"
          >
            <Maximize2 size={11} />
            全屏
          </button>
          {children}
        </div>
        {expanded && (
          <div
            className="fixed inset-0 z-50 flex flex-col bg-[var(--surface-0)]"
            role="dialog"
            aria-modal="true"
            aria-label="全屏界面"
          >
            <div className="flex shrink-0 items-center justify-end gap-2 border-b border-[var(--border-subtle)] px-3 py-2">
              <button
                type="button"
                onClick={() => setExpanded(false)}
                className={cn(
                  'inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px]',
                  'text-[var(--muted-foreground)] hover:text-[var(--foreground)]',
                  'focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-[var(--ring-halo)]',
                )}
                aria-label="退出全屏"
              >
                <Minimize2 size={11} />
                退出全屏
              </button>
            </div>
            <div className="min-h-0 flex-1 overflow-y-auto p-4">{children}</div>
          </div>
        )}
      </>
    );
  }

  if (mode === 'pip') {
    return (
      <div
        className={cn(
          // 右下角悬浮：`bottom-4 right-4` + 限高限宽，`z-40` 低于模态的 50
          'fixed bottom-4 right-4 z-40 w-[min(22rem,calc(100vw-2rem))]',
          'max-h-[60vh] overflow-y-auto rounded-xl',
          'border border-[var(--border-medium)] bg-[var(--surface-1)] shadow-lg',
          className,
        )}
        role="complementary"
        aria-label="悬浮界面"
      >
        {onDismiss && (
          <button
            type="button"
            onClick={onDismiss}
            className={cn(
              'absolute right-1.5 top-1.5 z-10 rounded p-1',
              'text-[var(--muted-foreground)] hover:text-[var(--foreground)]',
              'focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-[var(--ring-halo)]',
            )}
            aria-label="关闭悬浮界面"
          >
            <X size={12} />
          </button>
        )}
        <div className="p-3">{children}</div>
      </div>
    );
  }

  // inline：默认，不加任何容器
  return <div className={className}>{children}</div>;
}
