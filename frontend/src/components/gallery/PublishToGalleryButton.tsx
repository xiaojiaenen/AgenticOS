import React from 'react';
import { createPortal } from 'react-dom';
import { motion } from 'motion/react';
import { CheckCircle2, Globe, Loader2, RefreshCcw, XCircle } from 'lucide-react';
import { toast } from 'sonner';

import { apiFetch } from '../../services/apiClient';
import { toastError } from '../../lib/errors';

export type PublishedKind = 'ppt' | 'document' | 'sheet';

export type PublishedItemRecord = {
  id: number;
  kind: string;
  kind_label?: string;
  title: string;
  description?: string;
  status: string;
  source_ref?: string;
  short_code?: string | null;
  short_url?: string | null;
  reason?: string | null;
};

const STATUS_TEXT: Record<string, string> = {
  pending: '发布申请已提交，等待管理员审批',
  pending_update: '更新申请已提交，等待管理员审批（旧版本仍可访问）',
  approved: '审批已通过，正在生成发布文件',
  deployed: '已发布到作品库',
  rejected: '发布申请已被拒绝',
  cancelled: '已取消发布',
  failed: '发布失败',
};

/**
 * 「公开到作品库」按钮 —— PPT / 文档 / 表格共用。
 *
 * 文件型作品只能公开（用户明确要求）：没有服务端运行时，泄露即等于公开。
 * 因此这里不提供可见性选择，只提供标题与说明。
 */
export const PublishToGalleryButton: React.FC<{
  kind: PublishedKind;
  sessionId: string;
  /** 产物标识：PPT 是 artifact_id；文档/表格是版本目录名 */
  sourceRef: string;
  title: string;
  onPublished?: (record: PublishedItemRecord) => void;
}> = ({ kind, sessionId, sourceRef, title, onPublished }) => {
  const [open, setOpen] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const [status, setStatus] = React.useState<string | null>(null);
  const [statusReason, setStatusReason] = React.useState<string | null>(null);
  const [itemTitle, setItemTitle] = React.useState(title);
  const [description, setDescription] = React.useState('');
  const [error, setError] = React.useState<string | null>(null);

  React.useEffect(() => {
    if (!open) return;
    let cancelled = false;
    const refresh = async () => {
      try {
        const data = await apiFetch<{ items: PublishedItemRecord[] }>(
          '/api/v1/published-items',
          {},
          '查询发布状态失败',
        );
        if (cancelled) return;
        const mine = data.items.filter(
          (i) => i.kind === kind && i.source_ref === sourceRef,
        );
        // 同一产物可能残留多条历史记录（旧版本重复提交留下的）：优先展示
        // 进行中的那条，其次是已上架，最后才是失败/被拒。
        const picked =
          mine.find((i) => i.status === 'pending' || i.status === 'pending_update' || i.status === 'approved') ??
          mine.find((i) => i.status === 'deployed') ??
          mine[0];
        if (picked) {
          setStatus(picked.status);
          setStatusReason(picked.reason ?? null);
          if (picked.status === 'deployed' || picked.status === 'rejected' || picked.status === 'failed') {
            onPublished?.(picked);
          }
        }
      } catch {
        // 单次失败不打断
      }
    };
    // 打开弹窗立即查一次 —— 此前只等 5s 轮询，已发布作品在前 5 秒
    // 仍显示「提交发布申请」按钮，可重复提交。
    void refresh();
    const timer = setInterval(() => {
      void refresh();
    }, 5000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [open, kind, sourceRef, onPublished]);

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      const record = await apiFetch<PublishedItemRecord>(
        '/api/v1/published-items',
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            kind,
            session_id: sessionId,
            source_ref: sourceRef,
            title: itemTitle.trim(),
            description: description.trim(),
          }),
        },
        '提交发布申请失败',
      );
      setStatus(record.status);
      setStatusReason(record.reason ?? null);
      // 提示必须跟着真实状态走 —— 此前硬编码「已提交，等待管理员审批」，
      // 即使后端返回 deployed/failed 也照说等待审批（实测用户困惑）。
      if (record.status === 'deployed') {
        toast.success('该作品已发布，无需重复申请');
      } else if (record.status === 'pending_update') {
        toast.success('更新申请已提交，等待管理员审批（旧版本仍可访问）');
      } else if (record.status === 'approved') {
        toast.success('正在生成发布文件，请稍候');
      } else if (record.status === 'failed' || record.status === 'rejected') {
        toast.error(record.reason ? `发布${record.status === 'failed' ? '失败' : '被拒绝'}：${record.reason}` : STATUS_TEXT[record.status]);
      } else {
        toast.success('发布申请已提交，等待管理员审批');
      }
      onPublished?.(record);
    } catch (err) {
      const msg = toastError(err, '提交发布申请失败');
      setError(msg);
      toast.error(msg);
    } finally {
      setBusy(false);
    }
  };

  const statusTone =
    status === 'deployed'
      ? 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-800/60 dark:bg-emerald-950/40 dark:text-emerald-400'
      : status === 'rejected' || status === 'failed'
        ? 'border-rose-200 bg-rose-50 text-rose-700 dark:border-rose-800/60 dark:bg-rose-950/40 dark:text-rose-400'
        : 'border-amber-200 bg-amber-50 text-amber-700 dark:border-amber-800/60 dark:bg-amber-950/40 dark:text-amber-400';
  // 审批进行中（pending / pending_update / approved）不允许重复提交；
  // deployed 仍可再次提交 —— 这是「更新已发布产物」的入口。
  const approvalInFlight =
    status === 'pending' || status === 'pending_update' || status === 'approved';
  const submitLabel = approvalInFlight
    ? '审批中'
    : status === 'deployed'
      ? '更新发布'
      : '提交发布申请';

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        disabled={busy}
        className="inline-flex shrink-0 items-center gap-2 whitespace-nowrap rounded-xl bg-[var(--primary)] px-3 py-2 text-xs font-semibold text-[var(--primary-foreground)] transition-colors hover:opacity-90 disabled:opacity-60"
        title="公开到作品库（需管理员审批）"
        aria-label="公开到作品库"
      >
        {busy ? (
          <RefreshCcw size={14} className="animate-spin" />
        ) : (
          <Globe size={14} />
        )}
        公开
      </button>

      {/* 弹窗必须 **portal 到 body**。
          原来直接写在这里，用 `fixed inset-0` 定位 —— 但调用方是
          PptArtifactPanel 的 motion.aside（带 transform + overflow-hidden）。
          CSS 规范：祖先有 transform 时，`fixed` 的包含块变成那个祖先，
          于是遮罩只覆盖侧栏那一小块、表单被 overflow 裁掉（用户截图：
          弹窗下半截被 PPT 预览盖住）。挂到 body 才能盖满视口。 */}
      {open && createPortal(
        <div
          className="fixed inset-0 z-[100] flex items-center justify-center bg-black/40 p-4 backdrop-blur-sm"
          // 点遮罩关闭（弹窗内部的点击不冒泡到这里）
          onClick={(e) => {
            if (e.target === e.currentTarget) setOpen(false);
          }}
          role="presentation"
        >
          <motion.div
            initial={{ opacity: 0, y: 12, scale: 0.98 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            transition={{ duration: 0.2, ease: [0.16, 1, 0.3, 1] }}
            className="max-h-[85vh] w-[min(92%,420px)] overflow-y-auto rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface-1)] p-5 shadow-2xl"
            role="dialog"
            aria-modal="true"
            aria-label="公开到作品库"
          >
            <h3 className="mb-1 text-sm font-semibold text-[var(--foreground)]">公开到作品库</h3>
            <p className="mb-3 text-xs leading-relaxed text-[var(--muted-foreground)]">
              文件型作品只能公开：管理员审批通过后会生成可下载的文件并出现在作品库。
            </p>

            <label className="mb-3 block">
              <span className="mb-1.5 block text-[11px] font-semibold text-[var(--foreground)]">
                作品名
              </span>
              <input
                type="text"
                value={itemTitle}
                onChange={(e) => setItemTitle(e.target.value)}
                maxLength={200}
                className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-2)] px-3 py-2 text-sm outline-none transition-colors focus-visible:border-[var(--ring)]"
              />
            </label>

            <label className="mb-3 block">
              <span className="mb-1.5 block text-[11px] font-semibold text-[var(--foreground)]">
                作品说明
              </span>
              <textarea
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                maxLength={500}
                rows={3}
                placeholder="一句话介绍这个作品。管理员审批时能看到，作品库卡片上也会展示。"
                className="w-full resize-none rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-2)] px-3 py-2 text-sm leading-relaxed outline-none transition-colors placeholder:text-[var(--muted-foreground)] focus-visible:border-[var(--ring)]"
              />
            </label>

            {status && (
              <div className={`mb-3 rounded-lg border px-3 py-2 text-[11px] font-semibold ${statusTone}`}>
                <div className="flex items-center gap-2">
                  {status === 'deployed' ? (
                    <CheckCircle2 size={13} />
                  ) : status === 'rejected' || status === 'failed' ? (
                    <XCircle size={13} />
                  ) : (
                    <Loader2 size={13} className="animate-spin" />
                  )}
                  <span className="min-w-0 flex-1 truncate">
                    {STATUS_TEXT[status] ?? status}
                  </span>
                </div>
                {/* 失败/被拒时把后端原因显示出来，否则用户只看到「失败」无法定位 */}
                {statusReason && (status === 'failed' || status === 'rejected') && (
                  <p className="mt-1.5 max-h-24 overflow-y-auto break-words pl-[21px] font-normal leading-relaxed opacity-90">
                    {statusReason}
                  </p>
                )}
              </div>
            )}

            {error && (
              <div className="mb-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-[11px] text-rose-700 dark:border-rose-800/60 dark:bg-rose-950/40 dark:text-rose-400">
                {error}
              </div>
            )}

            <div className="flex items-center justify-end gap-2">
              <button
                type="button"
                onClick={() => setOpen(false)}
                className="rounded-lg px-3 py-1.5 text-xs font-medium text-[var(--muted-foreground)] hover:text-[var(--foreground)]"
              >
                关闭
              </button>
              <button
                type="button"
                onClick={() => void submit()}
                disabled={busy || !itemTitle.trim() || approvalInFlight}
                className="rounded-lg bg-[var(--primary)] px-3.5 py-1.5 text-xs font-semibold text-[var(--primary-foreground)] transition-colors hover:opacity-90 disabled:opacity-60"
              >
                {busy ? '提交中…' : submitLabel}
              </button>
            </div>
          </motion.div>
        </div>,
        document.body,
      )}
    </>
  );
};

export default PublishToGalleryButton;
