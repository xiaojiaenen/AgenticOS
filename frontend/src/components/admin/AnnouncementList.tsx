/**
 * 公告设计台：公告列表面板。
 * 从 AnnouncementManagement.tsx 拆出，纯结构拆分，逻辑不变。
 */
import { useState } from 'react';
import { BellRing, Loader2, Megaphone } from 'lucide-react';
import { cn } from '@/lib/utils';
import { Announcement } from '@/services/announcementService';
import { THEME_DEFS } from '@/components/announcement/announcementTheme';
import { Pagination } from './Pagination';

const PAGE_SIZE = 10;

function formatSafeDate(value: string): string {
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? '--' : d.toLocaleDateString('zh-CN');
}

export function AnnouncementList({
  items,
  selectedId,
  isLoading,
  onSelect,
}: {
  items: Announcement[];
  selectedId: number | null;
  isLoading: boolean;
  onSelect: (item: Announcement) => void;
}) {
  const [page, setPage] = useState(1);
  const totalPages = Math.max(1, Math.ceil(items.length / PAGE_SIZE));
  const safePage = Math.min(page, totalPages);
  const shown = items.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);
  return (
    <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-1)] p-5 shadow-sm">
      <div className="mb-4 flex items-center justify-between gap-3">
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-wide text-[var(--foreground)]">已保存公告</p>
          <h2 className="mt-1 text-xl font-semibold tracking-tight text-[var(--foreground)]">公告列表</h2>
        </div>
        <div className="flex h-11 w-11 items-center justify-center rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-1)] text-[var(--foreground)] shadow-sm">
          <Megaphone size={18} />
        </div>
      </div>

      {isLoading ? (
        <div className="flex h-52 items-center justify-center gap-3 rounded-lg border border-dashed border-[var(--border-subtle)] bg-[var(--surface-3)] text-sm font-medium text-[var(--muted-foreground)]">
          <Loader2 size={16} className="animate-spin" />
          正在加载公告
        </div>
      ) : items.length === 0 ? (
        <div className="flex h-52 flex-col items-center justify-center gap-3 rounded-lg border border-dashed border-[var(--border-subtle)] bg-[var(--surface-3)] text-center">
          <BellRing size={30} className="text-zinc-300" />
          <div>
            <p className="text-sm font-semibold text-[var(--foreground)]">还没有公告</p>
            <p className="mt-1 text-xs font-medium text-[var(--muted-foreground)]">先创建一条给用户的入场提示吧。</p>
          </div>
        </div>
      ) : (
        <div className="space-y-3">
          {shown.map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => onSelect(item)}
              className={cn(
                'w-full rounded-lg border px-4 py-4 text-left transition-all',
                selectedId === item.id
                  ? 'border-[var(--foreground)] bg-[var(--surface-2)] shadow-md'
                  : 'border-[var(--border-subtle)] bg-[var(--surface-1)] hover:border-[var(--border-subtle)] hover:shadow-sm',
              )}
            >
              <div className="flex items-start justify-between gap-3">
                <div className="h-11 w-11 rounded-lg" style={{ background: THEME_DEFS[item.theme]?.chipGradient ?? 'var(--surface-2)' }} />
                <div className="flex flex-wrap justify-end gap-2">
                  <span
                    className={cn(
                      'rounded-full px-2.5 py-1 text-[10px] font-semibold uppercase tracking-wide',
                      item.active_now ? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300' : 'bg-[var(--surface-2)] text-[var(--muted-foreground)]',
                    )}
                  >
                    {item.active_now ? 'live' : item.is_published ? 'scheduled' : 'draft'}
                  </span>
                </div>
              </div>
              <p className="mt-4 text-lg font-semibold tracking-tight text-[var(--foreground)]">{item.title}</p>
              <p className="mt-2 line-clamp-2 text-sm font-medium leading-6 text-[var(--muted-foreground)]">
                {item.subtitle || item.body || '暂无补充文案'}
              </p>
              <div className="mt-4 flex items-center justify-between gap-2 text-xs font-semibold text-[var(--muted-foreground)]">
                <div className="flex items-center gap-2">
                  <span>{item.eyebrow}</span>
                  <span
                    className={cn(
                      'inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px]',
                      item.content_format === 'html' ? 'bg-amber-50 text-amber-600' : 'bg-[var(--surface-2)] text-[var(--foreground)]',
                    )}
                  >
                    {item.content_format === 'html' ? 'HTML' : 'MD'}
                  </span>
                </div>
                <span>{formatSafeDate(item.updated_at)}</span>
              </div>
            </button>
          ))}
        </div>
      )}
      {items.length > PAGE_SIZE && (
        <Pagination
          currentPage={safePage}
          totalPages={totalPages}
          onPageChange={setPage}
          totalLabel={`共 ${items.length} 条`}
          dense
        />
      )}
    </div>
  );
}
