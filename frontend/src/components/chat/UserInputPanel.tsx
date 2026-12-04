import React, { useEffect, useRef, useState } from 'react';
import { motion } from 'motion/react';
import { AlertCircle, Loader2, Send } from 'lucide-react';
import type { UserInputRequest } from '../../services/agentService';
import { cn } from '../../lib/utils';

interface UserInputPanelProps {
  request: UserInputRequest | null;
  onSubmit: (values: Record<string, string>) => Promise<void>;
  onDismiss: () => void;
}

export const UserInputPanel = ({ request, onSubmit, onDismiss }: UserInputPanelProps) => {
  const [values, setValues] = useState<Record<string, string>>({});
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [minimized, setMinimized] = useState(false);
  const panelRef = useRef<HTMLFormElement>(null);
  const dismissRef = useRef<() => void>(onDismiss);
  dismissRef.current = onDismiss;

  // 新请求到达时清空上一轮填写缓存与错误，避免同名字段/密码回显串台
  useEffect(() => {
    setValues({});
    setError(null);
    setMinimized(false);
  }, [request]);

  // 打开时聚焦第一个输入框；Esc 折叠收起（避免无入口恢复造成后端死等）；字段过多时内部滚动
  useEffect(() => {
    if (!request || minimized) return;
    const firstField = panelRef.current?.querySelector<HTMLInputElement>('input:not([type="hidden"])');
    firstField?.focus();
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        setMinimized(true);
      }
    };
    document.addEventListener('keydown', handleKey);
    return () => document.removeEventListener('keydown', handleKey);
  }, [request, minimized]);

  if (!request) return null;

  if (minimized) {
    return (
      <div className="mb-2 flex items-center justify-between gap-3 rounded-xl border border-[var(--border-medium)] bg-[var(--surface-2)] px-3.5 py-2 text-xs">
        <span className="truncate font-medium text-[var(--foreground)]">
          AI 等待补充参数：{request.api_display_name || request.api_name}
        </span>
        <div className="flex shrink-0 items-center gap-2">
          <button
            type="button"
            onClick={() => setMinimized(false)}
            className="rounded-lg bg-[var(--primary)] px-2.5 py-1 font-medium text-[var(--primary-foreground)] hover:opacity-90"
          >
            继续填写
          </button>
          <button
            type="button"
            onClick={onDismiss}
            className="rounded-lg px-2 py-1 text-[var(--muted-foreground)] hover:bg-[var(--surface-3)]"
          >
            关闭
          </button>
        </div>
      </div>
    );
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);

    // 检查必填字段
    const missing = request.fields.filter(f => f.required && !values[f.key]?.trim());
    if (missing.length > 0) {
      setError(`请填写必填字段：${missing.map(f => f.label || f.key).join('、')}`);
      return;
    }

    setSubmitting(true);
    try {
      await onSubmit(values);
    } catch (err) {
      setError(err instanceof Error ? err.message : '提交失败');
    } finally {
      setSubmitting(false);
    }
  };

  const setField = (key: string, value: string) => {
    setValues(prev => ({ ...prev, [key]: value }));
  };

  return (
    <motion.div
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      exit={{ opacity: 0, y: 20 }}
      className="max-h-[60dvh] overflow-y-auto rounded-xl border border-[var(--border-medium)] bg-[var(--surface-3)] p-4 shadow-sm"
    >
      <div className="mb-3 flex items-center justify-between">
        <div>
          <p className="text-sm font-semibold text-[var(--foreground)]">
            需要输入参数
          </p>
          <p className="mt-0.5 text-xs font-medium text-[var(--muted-foreground)]">
            {request.api_display_name || request.api_name}
          </p>
        </div>
        <button
          type="button"
          onClick={() => setMinimized(true)}
          className="rounded-lg px-2.5 py-1 text-xs font-medium text-[var(--muted-foreground)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
        >
          稍后填写
        </button>
      </div>

      {request.message && (
        <p className="mb-3 text-xs font-medium text-[var(--muted-foreground)]">{request.message}</p>
      )}

      <form ref={panelRef} onSubmit={handleSubmit} className="space-y-2.5">
        {request.fields.map((field) => (
          <div key={field.key}>
            <label className="mb-1 block text-xs font-medium text-[var(--muted-foreground)]">
              {field.label || field.key}
              {field.required && <span className="ml-0.5 text-rose-500">*</span>}
            </label>
            {field.type === 'password' ? (
              <input
                type="password"
                value={values[field.key] || ''}
                onChange={(e) => setField(field.key, e.target.value)}
                placeholder={field.description || `输入${field.label || field.key}`}
                className="admin-input w-full text-sm"
                autoComplete="off"
              />
            ) : (
              <input
                type="text"
                value={values[field.key] || ''}
                onChange={(e) => setField(field.key, e.target.value)}
                placeholder={field.description || `输入${field.label || field.key}`}
                className="admin-input w-full text-sm"
              />
            )}
          </div>
        ))}

        {error && (
          <div role="alert" className="flex items-center gap-1.5 rounded-lg bg-red-50 px-3 py-2 text-xs font-medium text-red-700 dark:bg-red-500/10 dark:text-red-300">
            <AlertCircle size={14} />
            {error}
          </div>
        )}

        <button
          type="submit"
          disabled={submitting}
          className={cn(
            "flex w-full items-center justify-center gap-2 rounded-lg px-4 py-2 text-sm font-semibold transition-all active:scale-[0.98] focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-[var(--ring-halo)] focus-visible:ring-[var(--ring)]",
            submitting
              ? "bg-[var(--primary)] opacity-60 text-[var(--primary-foreground)]"
              : "bg-[var(--primary)] text-[var(--primary-foreground)] hover:opacity-90"
          )}
        >
          {submitting ? (
            <Loader2 size={16} className="animate-spin" />
          ) : (
            <Send size={16} />
          )}
          提交
        </button>
      </form>
    </motion.div>
  );
};
