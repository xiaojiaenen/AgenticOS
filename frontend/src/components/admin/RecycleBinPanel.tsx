/** 回收站：列出软删除的业务数据，支持恢复与物理清除（需 system:dangerous）。 */
import * as React from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Loader2, RotateCcw, Trash2 } from 'lucide-react';
import { toast } from 'sonner';

import { AdminPageHeader, ErrorBanner } from './shared';
import { Button } from '@/components/shadcn/button';
import { Badge } from '@/components/ui/Badge';
import { apiFetch } from '@/services/apiClient';

type RecycleItem = {
  kind: string;
  id: number;
  label: string;
  name: string;
  deleted_at: string | null;
  deleted_by: number | null;
};

const fetchRecycleBin = () => apiFetch<{ items: RecycleItem[] }>('/api/v1/recycle-bin');

export const RecycleBinPanel: React.FC = () => {
  const queryClient = useQueryClient();
  const [confirmPurge, setConfirmPurge] = React.useState<RecycleItem | null>(null);

  const { data, isLoading, error } = useQuery({
    queryKey: ['admin', 'recycle-bin'],
    queryFn: fetchRecycleBin,
  });

  const invalidate = () => queryClient.invalidateQueries({ queryKey: ['admin', 'recycle-bin'] });

  const restoreMutation = useMutation({
    mutationFn: (item: RecycleItem) =>
      apiFetch('/api/v1/recycle-bin/restore', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ kind: item.kind, id: item.id }),
      }),
    onSuccess: () => { toast.success('已恢复'); invalidate(); },
    onError: (e: unknown) => toast.error(e instanceof Error ? e.message : '恢复失败'),
  });

  const purgeMutation = useMutation({
    mutationFn: (item: RecycleItem) =>
      apiFetch('/api/v1/recycle-bin/purge', {
        method: 'DELETE',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ kind: item.kind, id: item.id }),
      }),
    onSuccess: () => { toast.success('已物理清除，不可恢复'); setConfirmPurge(null); invalidate(); },
    onError: (e: unknown) => toast.error(e instanceof Error ? e.message : '清除失败'),
  });

  const items = data?.items ?? [];

  return (
    <div className="space-y-5">
      <AdminPageHeader
        kicker="组织与系统"
        title="回收站"
        description="已删除的业务数据保留在这里，可恢复；物理清除后不可恢复。仅超级管理员可见。"
      />
      {error ? <ErrorBanner message="回收站加载失败，请刷新重试" /> : null}

      {isLoading ? (
        <div className="flex items-center gap-2 py-8 text-sm text-[var(--muted-foreground)]">
          <Loader2 className="h-4 w-4 animate-spin" /> 正在加载…
        </div>
      ) : items.length === 0 ? (
        <div className="rounded-lg border border-dashed border-[var(--border-medium)] p-10 text-center text-sm text-[var(--muted-foreground)]">
          回收站为空
        </div>
      ) : (
        <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-1)]">
          <div className="divide-y divide-[var(--border-subtle)]">
            {items.map((item) => (
              <div key={`${item.kind}-${item.id}`} className="flex items-center gap-3 p-3 sm:p-4">
                <Badge>{item.label}</Badge>
                <span className="min-w-0 flex-1 truncate text-sm text-[var(--foreground)]">{item.name}</span>
                <span className="hidden text-xs text-[var(--muted-foreground)] sm:block">
                  {item.deleted_at ? new Date(item.deleted_at).toLocaleString() : ''}
                </span>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={restoreMutation.isPending}
                  onClick={() => restoreMutation.mutate(item)}
                >
                  <RotateCcw className="mr-1 h-3.5 w-3.5" /> 恢复
                </Button>
                <Button
                  size="sm"
                  variant="destructive"
                  disabled={purgeMutation.isPending}
                  onClick={() => setConfirmPurge(item)}
                >
                  <Trash2 className="mr-1 h-3.5 w-3.5" /> 清除
                </Button>
              </div>
            ))}
          </div>
        </div>
      )}

      {confirmPurge && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-500/5 p-4 text-sm">
          <p className="text-[var(--foreground)]">
            确认物理清除「{confirmPurge.label} · {confirmPurge.name}」？此操作不可恢复。
          </p>
          <div className="mt-3 flex gap-2">
            <Button size="sm" variant="destructive" onClick={() => purgeMutation.mutate(confirmPurge)}>
              确认清除
            </Button>
            <Button size="sm" variant="outline" onClick={() => setConfirmPurge(null)}>取消</Button>
          </div>
        </div>
      )}
    </div>
  );
};
