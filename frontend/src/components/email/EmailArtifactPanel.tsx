/**
 * EmailArtifactPanel - 邮件预览 Artifact 面板
 * 在右侧边栏显示邮件预览，类似 PPT artifact 面板
 */

import React, { useState } from 'react';
import { motion } from 'motion/react';
import { Mail, Send, X, User, Users, FileText, XCircle } from 'lucide-react';

interface EmailArtifact {
  language: 'email';
  approvalId: string;
  to: string;
  subject: string;
  body: string;
  cc?: string;
  isHtml?: boolean;
}

interface EmailArtifactPanelProps {
  artifact: EmailArtifact;
  onClose: () => void;
  onConfirm: (approvalId: string) => void;
  onCancel: (approvalId: string) => void;
}

export const EmailArtifactPanel: React.FC<EmailArtifactPanelProps> = ({
  artifact,
  onClose,
  onConfirm,
  onCancel,
}) => {
  const [isSending, setIsSending] = useState(false);

  const handleConfirm = async () => {
    setIsSending(true);
    try {
      await onConfirm(artifact.approvalId);
    } finally {
      setIsSending(false);
    }
  };

  const handleCancel = () => {
    onCancel(artifact.approvalId);
  };

  return (
    <motion.div
      initial={{ opacity: 0, x: 24 }}
      animate={{ opacity: 1, x: 0 }}
      exit={{ opacity: 0, x: 24 }}
      transition={{ duration: 0.25, ease: [0.16, 1, 0.3, 1] }}
      className="fixed inset-0 z-30 flex h-full w-full flex-col overflow-hidden border-l border-[var(--border-subtle)] bg-[var(--surface-1)] text-[var(--foreground)] md:relative md:inset-auto md:z-20 md:w-[60%] md:shrink-0"
    >
      {/* Header */}
      <div className="flex items-center justify-between border-b border-[var(--border-subtle)] px-4 py-3">
        <div className="flex items-center gap-2">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-sky-100 text-sky-600 dark:bg-sky-500/20 dark:text-sky-400">
            <Mail size={16} />
          </div>
          <div>
            <h3 className="text-sm font-semibold text-[var(--foreground)]">邮件预览</h3>
            <p className="text-[10px] text-[var(--muted-foreground)]">确认后发送</p>
          </div>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="关闭邮件预览"
          className="rounded-lg p-1.5 text-[var(--muted-foreground)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--foreground)]"
        >
          <X size={16} />
        </button>
      </div>

      {/* Content */}
      <div className="flex-1 overflow-y-auto p-4">
        {/* 收件人 */}
        <div className="mb-4">
          <div className="mb-1.5 flex items-center gap-1.5">
            <User size={14} className="text-[var(--muted-foreground)]" />
            <span className="text-[10px] font-semibold uppercase tracking-wider text-[var(--muted-foreground)]">
              收件人
            </span>
          </div>
          <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-2)] px-3 py-2 text-sm text-[var(--foreground)]">
            {artifact.to}
          </div>
        </div>

        {/* 抄送 */}
        {artifact.cc && (
          <div className="mb-4">
            <div className="mb-1.5 flex items-center gap-1.5">
              <Users size={14} className="text-[var(--muted-foreground)]" />
              <span className="text-[10px] font-semibold uppercase tracking-wider text-[var(--muted-foreground)]">
                抄送
              </span>
            </div>
            <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-2)] px-3 py-2 text-sm text-[var(--foreground)]">
              {artifact.cc}
            </div>
          </div>
        )}

        {/* 主题 */}
        <div className="mb-4">
          <div className="mb-1.5 flex items-center gap-1.5">
            <FileText size={14} className="text-[var(--muted-foreground)]" />
            <span className="text-[10px] font-semibold uppercase tracking-wider text-[var(--muted-foreground)]">
              主题
            </span>
          </div>
          <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-2)] px-3 py-2 text-sm font-medium text-[var(--foreground)]">
            {artifact.subject}
          </div>
        </div>

        {/* 邮件内容 */}
        <div>
          <div className="mb-1.5 flex items-center gap-1.5">
            <Mail size={14} className="text-[var(--muted-foreground)]" />
            <span className="text-[10px] font-semibold uppercase tracking-wider text-[var(--muted-foreground)]">
              邮件内容
            </span>
          </div>
          <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-2)] p-3">
            {artifact.isHtml ? (
              <iframe
                srcDoc={artifact.body}
                className="h-80 w-full rounded border-0 bg-[var(--surface-1)]"
                sandbox=""
                title="邮件预览"
              />
            ) : (
              <div className="max-h-80 overflow-y-auto text-sm leading-relaxed text-[var(--foreground)]">
                <pre className="whitespace-pre-wrap font-sans">{artifact.body}</pre>
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Footer Actions */}
      <div className="border-t border-[var(--border-subtle)] p-4">
        <div className="flex gap-2">
          <button
            type="button"
            onClick={handleCancel}
            disabled={isSending}
            className="flex flex-1 items-center justify-center gap-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-1)] px-4 py-2.5 text-sm font-semibold text-[var(--foreground)] transition-colors hover:bg-[var(--surface-2)] active:scale-[0.98] disabled:opacity-50"
          >
            <XCircle size={16} />
            取消
          </button>
          <button
            type="button"
            onClick={handleConfirm}
            disabled={isSending}
            className="flex flex-1 items-center justify-center gap-2 rounded-xl bg-[var(--primary)] px-4 py-2.5 text-sm font-semibold text-[var(--primary-foreground)] transition-opacity hover:opacity-90 active:scale-[0.98] disabled:opacity-50"
          >
            {isSending ? (
              <motion.div
                animate={{ rotate: 360 }}
                transition={{ duration: 1, repeat: Infinity, ease: 'linear' }}
              >
                <Send size={16} />
              </motion.div>
            ) : (
              <Send size={16} />
            )}
            确认发送
          </button>
        </div>
      </div>
    </motion.div>
  );
};
