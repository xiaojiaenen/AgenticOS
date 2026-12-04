import React, { useEffect, useState } from 'react';
import { motion, AnimatePresence } from 'motion/react';
import { cn } from '../../lib/utils';
import { ChevronRight, HelpCircle, Loader2, Send } from 'lucide-react';

/** PPT 计划条目（后端 `submit_slide_plan` 的 `plan` 字段）。 */
export type SlidePlanItem = {
  slide_num: number | null;
  layout: string;
  title: string;
  content: string;
};

export type UserDecision = {
  decision_id: string;
  question: string;
  options: string[];
  context?: string;
  allow_custom?: boolean;
  /** 发起该决策的会话 ID（前端打标，流结束/停止时按会话精准清理悬挂卡片） */
  session_id?: string;
  /**
   * 结构化计划（§8.15）：后端 `submit_slide_plan` 在 `user_decision` 事件里
   * 额外下发 `plan` 数组，前端据此渲染**计划卡片**（页面列表 + 布局标签）
   * 而不是把 `context` 当大段纯文本塞进 `<pre>`。
   *
   * 拿不到时为 `undefined` → 回退纯文本渲染，向后兼容旧后端。
   */
  plan?: SlidePlanItem[];
  /** 决策种类（如 `ppt_slide_plan`），用于选择专用渲染分支。 */
  kind?: string;
};

/** 解析并校验后端下发的结构化计划（脏数据一律丢弃）。 */
function normalizePlan(raw: unknown): SlidePlanItem[] | undefined {
  if (!Array.isArray(raw)) return undefined;
  const items: SlidePlanItem[] = [];
  for (const entry of raw) {
    if (!entry || typeof entry !== 'object') continue;
    const e = entry as Record<string, unknown>;
    const slideNum =
      typeof e.slide_num === 'number' && Number.isFinite(e.slide_num)
        ? e.slide_num
        : null;
    items.push({
      slide_num: slideNum,
      layout: typeof e.layout === 'string' ? e.layout : '',
      title: typeof e.title === 'string' ? e.title : '',
      content: typeof e.content === 'string' ? e.content : '',
    });
  }
  return items.length > 0 ? items : undefined;
}

export function normalizeDecision(raw: unknown): UserDecision | null {
  if (!raw || typeof raw !== 'object') return null;
  const d = raw as Record<string, unknown>;
  if (typeof d.decision_id !== 'string' || typeof d.question !== 'string') return null;
  // options 可能是 JSON 字符串、逗号分隔字符串或非数组，统一处理
  let options: string[] = [];
  if (Array.isArray(d.options)) {
    options = d.options.filter((o): o is string => typeof o === 'string');
  } else if (typeof d.options === 'string') {
    // 先尝试 JSON 解析
    try {
      const parsed = JSON.parse(d.options);
      if (Array.isArray(parsed)) {
        options = parsed.filter((o): o is string => typeof o === 'string');
      }
    } catch {
      // JSON 解析失败，尝试逗号分隔
      options = d.options.split(',').map((s: string) => s.trim()).filter(Boolean);
    }
  }
  // 注意：不再因 options < 2 丢弃决策。后端工具会阻塞等待该 decision，
  // 静默丢弃等于 Agent 永久挂起且用户看不到任何面板；选项不足时由 UI
  // 降级为"仅自定义回答"。
  return {
    decision_id: d.decision_id,
    question: d.question,
    options,
    context: typeof d.context === 'string' ? d.context : undefined,
    allow_custom: d.allow_custom !== false,
    plan: normalizePlan(d.plan),
    kind: typeof d.kind === 'string' ? d.kind : undefined,
  };
}

/**
 * PPT 计划卡片（§8.15）：把结构化计划渲染成「页码 + 布局标签 + 标题」列表。
 *
 * 为什么不用 `<pre>` 纯文本：一份 12 页的计划会变成 30 多行等宽文字，
 * 用户很难在确认前快速扫读"第几页是什么布局、讲什么"。卡片式渲染让
 * 「确认/修改」这个决策有足够的信息密度支撑。
 */
const SlidePlanCard: React.FC<{ plan: SlidePlanItem[] }> = ({ plan }) => (
  <div
    className={cn(
      'mt-2 max-h-60 overflow-y-auto rounded-lg p-2.5',
      'border border-[var(--border-subtle)] bg-[var(--surface-2)]',
    )}
  >
    <ul className="space-y-1.5">
      {plan.map((item, idx) => (
        <li
          key={`${item.slide_num ?? idx}-${item.layout}`}
          className="flex items-start gap-2 text-xs leading-relaxed"
        >
          <span
            className={cn(
              'mt-px inline-flex h-4 min-w-4 shrink-0 items-center justify-center rounded px-1',
              'bg-[var(--surface-3)] font-mono text-[10px] font-semibold tabular-nums',
              'text-[var(--muted-foreground)]',
            )}
          >
            {item.slide_num ?? idx + 1}
          </span>
          {item.layout && (
            <span
              className={cn(
                'shrink-0 rounded px-1.5 py-px font-mono text-[10px]',
                'border border-[var(--border-subtle)] text-[var(--muted-foreground)]',
              )}
            >
              {item.layout}
            </span>
          )}
          <span className="min-w-0 flex-1 text-[var(--foreground)]">
            {item.title || (
              <span className="text-[var(--muted-foreground)]">（无标题）</span>
            )}
          </span>
        </li>
      ))}
    </ul>
    {plan.some((p) => p.content) && (
      <details className="mt-2 border-t border-[var(--border-subtle)] pt-2">
        <summary
          className={cn(
            'cursor-pointer select-none text-[11px] text-[var(--muted-foreground)]',
            'hover:text-[var(--foreground)]',
          )}
        >
          查看每页内容
        </summary>
        <ul className="mt-1.5 space-y-1">
          {plan.map((item, idx) =>
            item.content ? (
              <li key={`c-${idx}`} className="text-[11px] leading-relaxed">
                <span className="font-mono text-[var(--muted-foreground)]">
                  P{item.slide_num ?? idx + 1}：
                </span>
                <span className="text-[var(--muted-foreground)]">{item.content}</span>
              </li>
            ) : null,
          )}
        </ul>
      </details>
    )}
  </div>
);

type DecisionPanelProps = {
  decisions: UserDecision[];
  onDecision: (decisionId: string, answer: string) => Promise<boolean> | boolean | void;
};

export const DecisionPanel: React.FC<DecisionPanelProps> = ({ decisions, onDecision }) => {
  const [customInputs, setCustomInputs] = useState<Record<string, string>>({});
  // 提交中的决策：点击后立刻禁用，避免连点把同一个 decision 提交多遍
  const [submitting, setSubmitting] = useState<Record<string, boolean>>({});

  useEffect(() => {
    const alive = new Set(decisions.map((d) => d.decision_id));
    setSubmitting((prev) => {
      const next: Record<string, boolean> = {};
      let changed = false;
      for (const [id, value] of Object.entries(prev)) {
        if (alive.has(id)) next[id] = value;
        else changed = true;
      }
      return changed ? next : prev;
    });
  }, [decisions]);

  const answer = (decisionId: string, value: string): Promise<boolean> => {
    if (submitting[decisionId]) return Promise.resolve(false);
    setSubmitting((prev) => ({ ...prev, [decisionId]: true }));
    return Promise.resolve(onDecision(decisionId, value))
      .then((res) => {
        const ok = res !== false;
        if (!ok) {
          setSubmitting((prev) => {
            if (!prev[decisionId]) return prev;
            const next = { ...prev };
            delete next[decisionId];
            return next;
          });
        }
        return ok;
      })
      .catch(() => {
        setSubmitting((prev) => {
          if (!prev[decisionId]) return prev;
          const next = { ...prev };
          delete next[decisionId];
          return next;
        });
        return false;
      });
  };

  const handleCustomInput = (decisionId: string, value: string) => {
    setCustomInputs((prev) => ({ ...prev, [decisionId]: value }));
  };

  const handleSubmitCustom = (decisionId: string) => {
    const value = customInputs[decisionId]?.trim();
    if (!value) return;
    void answer(decisionId, value).then((ok) => {
      if (!ok) return;
      setCustomInputs((prev) => {
        const next = { ...prev };
        delete next[decisionId];
        return next;
      });
    });
  };

  const decisionsContent = decisions.length > 0 ? (
    <>
      <div className={cn("mb-2 flex items-center gap-2", "text-[var(--muted-foreground)]")}>
        <HelpCircle size={17} />
        <span className="text-xs font-semibold uppercase tracking-[0.16em]">需要你的决策</span>
      </div>
      <div className="flex flex-col gap-3">
        {decisions.map((decision) => (
          <div
            key={decision.decision_id}
            className={cn("flex flex-col gap-3 rounded-2xl px-3 py-3", "border border-[var(--border-subtle)] bg-[var(--surface-1)]")}
          >
            <div>
              <p className={cn("text-sm font-semibold", "text-[var(--foreground)]")}>{decision.question}</p>
              {/* 结构化计划卡片优先（§8.15）：后端下发 `plan` 时按页渲染成
                  列表 + 布局标签，比一整段 `<pre>` 文本易读得多。
                  拿不到 `plan` 时回退纯文本，向后兼容旧后端。 */}
              {decision.plan && decision.plan.length > 0 ? (
                <SlidePlanCard plan={decision.plan} />
              ) : (
                decision.context && (
                  <div className={cn("mt-2 max-h-60 overflow-y-auto rounded-lg p-2.5", "border border-[var(--border-subtle)] bg-[var(--surface-2)]")}>
                    <pre className={cn("whitespace-pre-wrap break-words text-xs leading-relaxed font-mono", "text-[var(--muted-foreground)]")}>{decision.context}</pre>
                  </div>
                )
              )}
            </div>

            {decision.options.length > 0 ? (
              <div className="flex flex-wrap gap-2">
                {decision.options.map((option, idx) => {
                  const pending = Boolean(submitting[decision.decision_id]);
                  return (
                    <button
                      key={idx}
                      type="button"
                      disabled={pending}
                      onClick={() => answer(decision.decision_id, option)}
                      className={cn(
                        'inline-flex items-center gap-1.5 rounded-full bg-[var(--primary)] px-4 py-2 text-xs font-semibold text-[var(--primary-foreground)] transition-colors hover:opacity-90 active:scale-95 disabled:cursor-not-allowed disabled:opacity-60',
                        'focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-[var(--ring-halo)] focus-visible:ring-[var(--ring)]',
                      )}
                    >
                      {pending ? <Loader2 size={12} className="animate-spin" /> : <ChevronRight size={12} />}
                      {option}
                    </button>
                  );
                })}
              </div>
            ) : (
              <p className="text-xs text-[var(--muted-foreground)]">
                该决策未提供预设选项，请在下方输入你的回答。
              </p>
            )}

            {decision.allow_custom !== false && (
              <div className="flex items-center gap-2">
                <input
                  type="text"
                  placeholder="或输入自定义答案..."
                  aria-label={`自定义回答：${decision.question}`}
                  disabled={Boolean(submitting[decision.decision_id])}
                  value={customInputs[decision.decision_id] || ''}
                  onChange={(e) => handleCustomInput(decision.decision_id, e.target.value)}
                  onKeyDown={(e) => {
                    if (e.nativeEvent.isComposing || e.key === 'Process') return;
                    if (e.key === 'Enter') handleSubmitCustom(decision.decision_id);
                  }}
                  className={cn("flex-1 rounded-xl border px-3 py-1.5 text-xs outline-none transition-colors focus-visible:ring-[3px] focus-visible:ring-[var(--ring-halo)] disabled:opacity-60", "border-[var(--border-subtle)] bg-[var(--surface-1)] text-[var(--foreground)] placeholder:text-[var(--muted-foreground)]")}
                />
                <button
                  type="button"
                  onClick={() => handleSubmitCustom(decision.decision_id)}
                  disabled={!customInputs[decision.decision_id]?.trim() || submitting[decision.decision_id]}
                  className={cn("rounded-lg p-1.5 transition-colors disabled:opacity-40", "text-[var(--foreground)] hover:bg-[var(--surface-2)]")}
                  aria-label="发送自定义答案"
                >
                  {submitting[decision.decision_id] ? (
                    <Loader2 size={14} className="animate-spin" />
                  ) : (
                    <Send size={14} />
                  )}
                </button>
              </div>
            )}
          </div>
        ))}
      </div>
    </>
  ) : null;

  return (
    <AnimatePresence>
      {decisions.length > 0 && (
        <motion.div
          initial={{ opacity: 0, y: 12, scale: 0.98 }}
          animate={{ opacity: 1, y: 0, scale: 1 }}
          exit={{ opacity: 0, y: 8, scale: 0.98 }}
          transition={{ duration: 0.28, ease: [0.16, 1, 0.3, 1] }}
          className={cn("mb-0", "rounded-2xl border border-[var(--border-strong)] bg-[var(--surface-3)] shadow-xl backdrop-blur-2xl px-5 py-4")}
        >
          <div className="w-full">{decisionsContent}</div>
        </motion.div>
      )}
    </AnimatePresence>
  );
};
