/**
 * 聊天记录：TanStack Query 数据层（列表 useQuery + 详情 useInfiniteQuery）
 * + TanStack Table + shadcn Dialog/AlertDialog。
 * 后端 API 不变（services/conversationService.ts）。
 */
import * as React from 'react';
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { ColumnDef } from '@tanstack/react-table';
import { toast } from 'sonner';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import {
  BrainCircuit,
  Eye,
  Lock,
  Loader2,
  MessageSquare,
  RefreshCw,
  Search,
  Trash2,
  Wrench,
} from 'lucide-react';
import { DataTable } from './data-table';
import { RowActions } from './RowActions';
import { Pagination } from './Pagination';
import { AdminPageHeader, ErrorBanner, KpiPill } from './shared';
import { Button } from '@/components/shadcn/button';
import { Input } from '@/components/shadcn/input';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/shadcn/dialog';
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/shadcn/alert-dialog';
import { formatApiDateTime } from '@/lib/datetime';
import { cn } from '@/lib/utils';
import {
  AdminConversation,
  AdminConversationDetail,
  AdminConversationDetailMessage,
  deleteConversation,
  getConversationDetail,
  listConversations,
} from '@/services/conversationService';
import { ChatAnalytics } from './ChatAnalytics';
import { toastError } from '../../lib/errors';

const ITEMS_PER_PAGE = 12;
const DETAIL_MESSAGES_PAGE_SIZE = 20;

function formatNumber(value: number): string {
  return Intl.NumberFormat('zh-CN', { notation: value >= 10000 ? 'compact' : 'standard' }).format(value);
}

function formatBytes(value: number): string {
  if (!value) return '0 B';
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / 1024 / 1024).toFixed(1)} MB`;
}

function formatLatency(value: number): string {
  if (!value) return '0ms';
  return value >= 1000 ? `${(value / 1000).toFixed(1)}s` : `${value}ms`;
}

function roleLabel(role?: string | null): string {
  if (role === 'user') return '用户';
  if (role === 'model' || role === 'assistant') return '模型';
  if (role === 'tool') return '工具';
  if (role === 'system') return '系统';
  return '消息';
}

function roleTone(role?: string | null): string {
  // 语义色必须成对写 dark:：这些胶囊的背景在深色下若仍是浅色块、
  // 文字又是固定深色，会变成刺眼的亮底深字；反之漏 dark: 的深色文字
  // 落在 token 深色底上则不可读（本文件曾因此整块内容看不见）。
  if (role === 'user') return 'border-zinc-200 bg-zinc-100 text-zinc-800 dark:border-zinc-700 dark:bg-zinc-800 dark:text-zinc-200';
  if (role === 'model' || role === 'assistant') return 'border-emerald-100 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300';
  if (role === 'tool') return 'border-teal-100 bg-teal-50 text-teal-700 dark:border-teal-500/30 dark:bg-teal-500/10 dark:text-teal-300';
  if (role === 'system') return 'border-amber-100 bg-amber-50 text-amber-700 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-300';
  return 'border-[var(--border-subtle)] bg-[var(--surface-2)] text-[var(--muted-foreground)]';
}

function formatJson(value?: Record<string, unknown> | null): string {
  if (!value || Object.keys(value).length === 0) return '{}';
  return JSON.stringify(value, null, 2);
}

function AdminMarkdown({ text }: { text: string }) {
  return (
    <div className="prose prose-sm prose-slate max-w-none prose-p:my-2 prose-pre:my-3 prose-pre:whitespace-pre-wrap prose-pre:break-words prose-code:break-words">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          a: ({ children, href }) => (
            <a href={href} target="_blank" rel="noreferrer">
              {children}
            </a>
          ),
          pre: ({ children }) => (
            <pre className="visible-scrollbar overflow-x-auto rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-2)] p-4 text-[var(--foreground)] shadow-none">
              {children}
            </pre>
          ),
          code: ({ children, className }) => (
            <code className={className ? `${className} font-mono` : 'rounded-md bg-[var(--surface-2)] px-1 py-0.5 font-mono text-[var(--muted-foreground)]'}>
              {children}
            </code>
          ),
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}

function ToolCallBlock({ message }: { message: AdminConversationDetailMessage }) {
  const toolCalls = message.tool_calls || [];
  const toolResults = message.tool_results || [];
  if (toolCalls.length === 0 && toolResults.length === 0 && !message.reasoning_text) return null;

  return (
    <div className="mt-3 space-y-3">
      {message.reasoning_text && (
        <details className="group rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-2)]/80 px-4 py-3 [&_summary::-webkit-details-marker]:hidden">
          <summary className="flex cursor-pointer select-none items-center gap-2 text-xs font-semibold tracking-wide text-[var(--muted-foreground)]">
            <BrainCircuit size={14} />
            思考过程
          </summary>
          <div className="mt-3 whitespace-pre-wrap break-words border-t border-[var(--border-subtle)]/70 pt-3 text-sm font-medium leading-6 text-[var(--muted-foreground)]">
            {message.reasoning_text}
          </div>
        </details>
      )}

      {toolCalls.map((tool) => (
        <details
          key={`${message.id}-call-${tool.id || tool.name}`}
          open
          className="group rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-2)]/55 px-4 py-3 [&_summary::-webkit-details-marker]:hidden"
        >
          <summary className="flex cursor-pointer select-none items-center justify-between gap-3">
            <span className="flex min-w-0 items-center gap-2">
              <Wrench size={14} className="text-[var(--foreground)]" />
              <span className="truncate font-mono text-xs font-semibold uppercase tracking-wide text-[var(--muted-foreground)]">
                {tool.name}
              </span>
            </span>
            <span className="rounded-full bg-[var(--surface-1)] px-2 py-1 text-[10px] font-semibold text-[var(--muted-foreground)]">调用参数</span>
          </summary>
          <pre className="visible-scrollbar mt-3 max-h-72 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-1)] p-3 text-xs font-medium leading-5 text-[var(--muted-foreground)]">
            {formatJson(tool.arguments)}
          </pre>
        </details>
      ))}

      {toolResults.map((result) => {
        const isError = result.status === 'error';
        return (
          <details
            key={`${message.id}-result-${result.tool_call_id || result.name || result.result.slice(0, 12)}`}
            open
            className={cn(
              'group rounded-lg border px-4 py-3 [&_summary::-webkit-details-marker]:hidden',
              isError
                ? 'border-rose-100 bg-rose-50/70 dark:border-rose-500/30 dark:bg-rose-500/10'
                : 'border-teal-100 bg-teal-50/60 dark:border-teal-500/30 dark:bg-teal-500/10',
            )}
          >
            <summary className="flex cursor-pointer select-none items-center justify-between gap-3">
              <span className="flex min-w-0 items-center gap-2">
                <Wrench size={14} className={isError ? 'text-rose-700 dark:text-rose-300' : 'text-teal-700 dark:text-teal-300'} />
                <span className={cn('truncate text-xs font-semibold tracking-wide', isError ? 'text-rose-800 dark:text-rose-200' : 'text-teal-800 dark:text-teal-200')}>
                  {result.name || result.tool_call_id || '工具返回结果'}
                </span>
              </span>
              <span className={cn('rounded-full bg-[var(--surface-1)] px-2 py-1 text-[10px] font-semibold', isError ? 'text-rose-600 dark:text-rose-300' : 'text-teal-600 dark:text-teal-300')}>
                {isError ? '失败' : '结果'}
              </span>
            </summary>
            <pre className="visible-scrollbar mt-3 max-h-80 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-1)] p-3 text-xs font-medium leading-5 text-[var(--foreground)]">
              {result.result || '工具没有返回可展示内容。'}
            </pre>
          </details>
        );
      })}
    </div>
  );
}

// ---------------------------------------------------------------------------
// 会话详情弹窗
// ---------------------------------------------------------------------------

function ConversationDetailDialog({
  sessionId,
  onClose,
}: {
  sessionId: string;
  onClose: () => void;
}) {
  const [injectedPreview, setInjectedPreview] = React.useState<AdminConversationDetailMessage | null>(null);

  const detailQuery = useInfiniteQuery({
    queryKey: ['admin', 'conversation', sessionId],
    queryFn: ({ pageParam }) =>
      getConversationDetail(sessionId, {
        messagesOffset: pageParam,
        messagesLimit: DETAIL_MESSAGES_PAGE_SIZE,
      }),
    initialPageParam: 0,
    getNextPageParam: (lastPage, allPages) => {
      const loaded = allPages.reduce((sum, page) => sum + page.messages.length, 0);
      return loaded < lastPage.message_count ? loaded : undefined;
    },
  });

  const detail = detailQuery.data?.pages[0] ?? null;
  const messages: AdminConversationDetailMessage[] =
    detailQuery.data?.pages.flatMap((page) => page.messages) ?? [];

  return (
    <Dialog open onOpenChange={(next) => !next && onClose()}>
      <DialogContent className="flex max-h-[90vh] w-[min(1200px,calc(100vw-32px))] max-w-none flex-col overflow-hidden sm:max-w-none">
        <DialogHeader>
          <DialogTitle className="text-left">
            {detail?.user_name || detail?.user_email || sessionId}
          </DialogTitle>
          <DialogDescription className="text-left">
            会话详情 · {detail?.session_id || sessionId}
          </DialogDescription>
        </DialogHeader>

        <div className="grid flex-1 grid-cols-1 overflow-hidden xl:grid-cols-[340px_minmax(0,1fr)]">
          <div className="overflow-y-auto border-zinc-100 p-4 xl:border-r">
            {detailQuery.isLoading ? (
              <div className="flex h-48 items-center justify-center gap-3 text-sm font-medium text-[var(--muted-foreground)]">
                <Loader2 size={18} className="animate-spin" />
                正在加载详情
              </div>
            ) : detailQuery.isError ? (
              <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm font-medium text-rose-700">
                {(detailQuery.error as Error).message || '会话详情加载失败'}
              </div>
            ) : detail ? (
              <div className="space-y-3">
                <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-1)] p-4 shadow-sm">
                  <p className="text-[11px] font-semibold uppercase tracking-wide text-[var(--foreground)]">摘要</p>
                  <p className="mt-2 text-sm font-medium leading-6 text-[var(--muted-foreground)]">
                    {detail.summary || '暂无摘要'}
                  </p>
                </div>

                <div className="grid grid-cols-2 gap-3">
                  {[
                    { label: '消息数', value: formatNumber(detail.message_count) },
                    { label: 'Token', value: formatNumber(detail.total_tokens) },
                    { label: '模型调用', value: formatNumber(detail.llm_calls) },
                    { label: '工具调用', value: formatNumber(detail.tool_calls) },
                  ].map((item) => (
                    <div key={item.label} className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-2)] px-3.5 py-3">
                      <p className="text-[11px] font-semibold tracking-wide text-[var(--muted-foreground)]">{item.label}</p>
                      <p className="mt-1.5 text-xl font-semibold text-[var(--foreground)]">{item.value}</p>
                    </div>
                  ))}
                </div>

                <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-1)] p-4 shadow-sm">
                  <p className="text-[11px] font-semibold uppercase tracking-wide text-[var(--foreground)]">会话信息</p>
                  <div className="mt-2.5 space-y-2 text-sm font-medium text-[var(--muted-foreground)]">
                    <p>用户：{detail.user_name || '-'}</p>
                    <p>邮箱：{detail.user_email || '-'}</p>
                    {detail.agent_profile_name && (
                      <p>
                        智能体：
                        <span className="inline-block rounded-full border border-[var(--border-subtle)]/70 bg-[var(--surface-2)]/80 px-2.5 py-0.5 text-xs font-medium text-[var(--foreground)]">
                          {detail.agent_profile_name}
                        </span>
                      </p>
                    )}
                    <p>创建时间：{formatApiDateTime(detail.created_at)}</p>
                    <p>更新时间：{formatApiDateTime(detail.updated_at)}</p>
                    <p>平均耗时：{formatLatency(detail.avg_latency_ms)}</p>
                    <p>模型：{detail.model_names.length > 0 ? detail.model_names.join(' / ') : '-'}</p>
                  </div>
                </div>

                {detail.artifacts && detail.artifacts.length > 0 && (
                  <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-1)] p-4 shadow-sm">
                    <p className="text-[11px] font-semibold uppercase tracking-wide text-[var(--foreground)]">
                      会话产物（{detail.artifacts.length}）
                    </p>
                    <div className="mt-2.5 space-y-1.5">
                      {detail.artifacts.map((artifact) => (
                        <a
                          key={artifact.name}
                          href={artifact.kind === 'image' ? artifact.url : `${artifact.url}/preview`}
                          target="_blank"
                          rel="noreferrer"
                          className="flex items-center gap-2 rounded-md border border-[var(--border-subtle)] bg-[var(--surface-2)] px-2.5 py-2 text-xs transition-colors hover:bg-[var(--surface-3)]"
                        >
                          {artifact.kind === 'image' && (
                            <img src={artifact.url} alt="" className="h-9 w-9 rounded object-cover" loading="lazy" />
                          )}
                          <span className="rounded bg-[var(--surface-1)] px-1.5 py-0.5 text-[10px] font-semibold uppercase text-[var(--muted-foreground)]">
                            {artifact.kind}
                          </span>
                          <span className="min-w-0 flex-1 truncate text-[var(--foreground)]">{artifact.name}</span>
                          <span className="text-[10px] text-[var(--muted-foreground)]">{formatBytes(artifact.size)}</span>
                        </a>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            ) : null}
          </div>

          <div
            className="overflow-y-auto p-4"
            onScroll={(event) => {
              const el = event.currentTarget;
              if (
                el.scrollHeight - el.scrollTop - el.clientHeight < 160 &&
                detailQuery.hasNextPage &&
                !detailQuery.isFetchingNextPage
              ) {
                void detailQuery.fetchNextPage();
              }
            }}
          >
            <div className="mb-4 flex items-center justify-between">
              <div>
                <p className="text-[11px] font-semibold uppercase tracking-wide text-[var(--foreground)]">消息时间线</p>
                <h4 className="mt-1 text-base font-semibold text-[var(--foreground)]">完整会话内容</h4>
              </div>
              <div className="rounded-full border border-[var(--border-subtle)] bg-[var(--surface-1)] px-3 py-1 text-xs font-semibold text-[var(--muted-foreground)]">
                已加载 {messages.length} / {detail?.message_count ?? 0} 条
              </div>
            </div>

            {detailQuery.isLoading ? (
              <div className="flex h-64 items-center justify-center gap-3 text-sm font-medium text-[var(--muted-foreground)]">
                <Loader2 size={18} className="animate-spin" />
                正在加载消息
              </div>
            ) : detailQuery.isError ? (
              <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm font-medium text-rose-700">
                {(detailQuery.error as Error).message || '会话详情加载失败'}
              </div>
            ) : messages.length > 0 ? (
              <div className="space-y-3">
                {messages.map((message) => (
                  <div key={message.id} className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-1)] p-3.5 shadow-sm">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className={`rounded-full border px-3 py-1 text-[11px] font-semibold ${roleTone(message.role)}`}>
                        {roleLabel(message.role)}
                      </span>
                      <span className="text-xs font-medium text-[var(--muted-foreground)]">
                        {formatApiDateTime(message.created_at)}
                      </span>
                    </div>
                    {message.is_injected ? (
                      <button
                        type="button"
                        onClick={() => setInjectedPreview(message)}
                        className="mt-3 inline-flex items-center gap-1.5 rounded-full border border-[var(--border-subtle)] bg-[var(--surface-2)] px-3 py-1 text-xs font-medium text-[var(--muted-foreground)] transition-colors hover:text-[var(--foreground)]"
                      >
                        <Lock size={12} />
                        自动注入内容 · 点击查看
                      </button>
                    ) : message.text ? (
                      <AdminMarkdown text={message.text} />
                    ) : message.tool_calls && message.tool_calls.length > 0 ? (
                      <p className="mt-3 text-xs font-medium text-[var(--muted-foreground)]">
                        调用工具：{message.tool_calls.map((tool) => tool.name).join('、')}
                      </p>
                    ) : null}
                    <ToolCallBlock message={message} />
                  </div>
                ))}
                {detailQuery.hasNextPage && (
                  <div className="pt-2 text-center">
                    <Button
                      type="button"
                      variant="outline"
                      onClick={() => void detailQuery.fetchNextPage()}
                      disabled={detailQuery.isFetchingNextPage}
                      className="gap-2"
                    >
                      {detailQuery.isFetchingNextPage ? (
                        <Loader2 size={16} className="animate-spin" />
                      ) : null}
                      加载更多消息
                    </Button>
                  </div>
                )}
              </div>
            ) : (
              <div className="flex h-56 items-center justify-center rounded-lg border border-dashed border-[var(--border-subtle)] bg-[var(--surface-1)] text-sm font-medium text-[var(--muted-foreground)]">
                这条会话还没有可展示的消息内容
              </div>
            )}
          </div>

          {injectedPreview ? (
            <div
              className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 p-6"
              onClick={() => setInjectedPreview(null)}
            >
              <div
                className="max-h-[70vh] w-full max-w-[760px] overflow-auto rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-1)] p-5 shadow-2xl"
                onClick={(event) => event.stopPropagation()}
              >
                <div className="mb-3 flex items-center justify-between">
                  <span className="flex items-center gap-2 text-sm font-semibold text-[var(--foreground)]">
                    <Lock size={14} />
                    自动注入内容（只读）
                  </span>
                  <Button type="button" variant="outline" size="sm" onClick={() => setInjectedPreview(null)}>
                    关闭
                  </Button>
                </div>
                <pre className="whitespace-pre-wrap break-words rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-2)] p-3 text-xs leading-5 text-[var(--muted-foreground)]">
                  {injectedPreview.text || '（无内容）'}
                </pre>
              </div>
            </div>
          ) : null}
        </div>
      </DialogContent>
    </Dialog>
  );
}

// ---------------------------------------------------------------------------
// 主页面
// ---------------------------------------------------------------------------

export const ChatHistory = () => {
  const queryClient = useQueryClient();

  const [currentPage, setCurrentPage] = React.useState(1);
  const [searchInput, setSearchInput] = React.useState('');
  const [searchQuery, setSearchQuery] = React.useState('');
  const [showAnalytics, setShowAnalytics] = React.useState(false);
  // 分析面板时间范围（原硬编码 14，与仪表盘选择脱节）
  const [timeRange, setTimeRange] = React.useState(14);
  const [deletingId, setDeletingId] = React.useState<string | null>(null);
  const [detailSessionId, setDetailSessionId] = React.useState<string | null>(null);

  React.useEffect(() => {
    const timer = window.setTimeout(() => {
      setSearchQuery(searchInput);
      setCurrentPage(1);
    }, 180);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  const conversationsQuery = useQuery({
    queryKey: ['admin', 'conversations', currentPage, searchQuery],
    queryFn: () =>
      listConversations({
        search: searchQuery,
        offset: (currentPage - 1) * ITEMS_PER_PAGE,
        limit: ITEMS_PER_PAGE,
      }),
    placeholderData: (prev) => prev,
  });

  const items = conversationsQuery.data?.items ?? [];
  const total = conversationsQuery.data?.total ?? 0;
  const totalPages = Math.max(1, Math.ceil(total / ITEMS_PER_PAGE));

  const deleteMutation = useMutation({
    mutationFn: (sessionId: string) => deleteConversation(sessionId),
    onSuccess: (_data, sessionId) => {
      toast.success('会话已删除');
      setDeletingId(null);
      if (detailSessionId !== null && detailSessionId === sessionId) setDetailSessionId(null);
      if (items.length === 1 && currentPage > 1) {
        setCurrentPage((page) => page - 1);
      } else {
        void queryClient.invalidateQueries({ queryKey: ['admin', 'conversations'] });
      }
    },
    onError: (err: Error) => {
      toast.error(toastError(err, '删除对话失败'));
      setDeletingId(null);
    },
  });

  // 注意：这些合计只统计当前页数据，标签必须带「本页」字样，
  // 否则用户会误以为是全局统计
  const pageTotals = {
    tokens: items.reduce((sum, item) => sum + item.total_tokens, 0),
    calls: items.reduce((sum, item) => sum + item.llm_calls, 0),
    tools: items.reduce((sum, item) => sum + item.tool_calls, 0),
  };

  const columns = React.useMemo<ColumnDef<AdminConversation, unknown>[]>(
    () => [
      {
        id: 'user',
        header: '用户',
        cell: ({ row }) => {
          const item = row.original;
          return (
            <div className="min-w-0">
              <p className="truncate text-sm font-semibold text-[var(--foreground)]">
                {item.user_name || '未知用户'}
              </p>
              <p className="mt-0.5 truncate text-xs font-medium text-[var(--muted-foreground)]">
                {item.user_email || item.session_id}
              </p>
              {item.agent_profile_name && (
                <span className="mt-1 inline-block max-w-full truncate rounded-full border border-[var(--border-subtle)]/70 bg-[var(--surface-2)]/80 px-2.5 py-0.5 text-[11px] font-medium text-[var(--foreground)]">
                  {item.agent_profile_name}
                </span>
              )}
              {/* 来源标志：外部 API Key 网关的调用记录不在网页对话页出现，
                  只在这里打标记 —— 否则用户会困惑"我什么时候问过这个" */}
              {item.source === 'external_api' && (
                <span
                  className="mt-1 ml-1 inline-flex items-center rounded-full border border-amber-300/70 bg-amber-50 px-2.5 py-0.5 text-[11px] font-medium text-amber-800"
                  title="由外部接口（API Key）调用产生，不在网页对话页显示"
                >
                  外部接口
                </span>
              )}
            </div>
          );
        },
      },
      {
        id: 'summary',
        header: '摘要',
        enableSorting: false,
        cell: ({ row }) => {
          const item = row.original;
          return (
            <div className="min-w-0">
              <p className="max-w-[320px] truncate text-sm font-semibold text-[var(--foreground)]">
                {item.summary || item.first_message || '暂无摘要'}
              </p>
              <p className="mt-0.5 max-w-[320px] truncate text-xs font-medium text-[var(--muted-foreground)]">
                {item.last_message || '暂无最新消息'}
              </p>
            </div>
          );
        },
      },
      {
        accessorKey: 'message_count',
        header: '消息数',
        meta: { align: 'right', numeric: true },
        cell: ({ getValue }) => (
          <span className="text-sm font-semibold text-[var(--foreground)]">{formatNumber(Number(getValue()))}</span>
        ),
      },
      {
        accessorKey: 'total_tokens',
        header: 'Token',
        meta: { align: 'right', numeric: true },
        cell: ({ getValue }) => (
          <span className="text-sm font-semibold text-[var(--foreground)]">{formatNumber(Number(getValue()))}</span>
        ),
      },
      {
        id: 'calls',
        header: '模型/工具',
        enableSorting: false,
        meta: { align: 'right', numeric: true },
        cell: ({ row }) => (
          <span className="text-sm font-medium text-[var(--muted-foreground)]">
            {formatNumber(row.original.llm_calls)} / {formatNumber(row.original.tool_calls)}
          </span>
        ),
      },
      {
        accessorKey: 'updated_at',
        header: '更新时间',
        cell: ({ row }) => (
          <div>
            <p className="text-sm font-medium text-[var(--foreground)]">{formatApiDateTime(row.original.updated_at)}</p>
            <p className="mt-0.5 text-xs font-medium text-[var(--muted-foreground)]">{formatLatency(row.original.avg_latency_ms)}</p>
          </div>
        ),
      },
      {
        id: 'actions',
        header: () => <span className="block text-right">操作</span>,
        meta: { align: 'right' },
        enableSorting: false,
        cell: ({ row }) => {
          const item = row.original;
          return (
            <RowActions
              actions={[
                {
                  label: '查看详情',
                  icon: <Eye size={14} />,
                  onClick: () => setDetailSessionId(item.session_id),
                },
                {
                  label: '删除会话',
                  icon: <Trash2 size={14} />,
                  tone: 'danger',
                  onClick: () => setDeletingId(item.session_id),
                },
              ]}
            />
          );
        },
      },
    ],
    [],
  );

  return (
    <div className="space-y-3">
      <AdminPageHeader
        kicker="聊天记录"
        title="会话列表"
        actions={
          <>
            <Button
              variant={showAnalytics ? 'default' : 'outline'}
              size="sm"
              onClick={() => setShowAnalytics((prev) => !prev)}
            >
              {showAnalytics ? '隐藏分析' : '数据分析'}
            </Button>
            {showAnalytics && (
              <div role="group" aria-label="分析时间范围" className="flex items-center gap-1 rounded-lg border border-[var(--border-subtle)] p-0.5">
                {[7, 14, 30].map((d) => (
                  <button
                    key={d}
                    type="button"
                    onClick={() => setTimeRange(d)}
                    aria-pressed={timeRange === d}
                    className={`rounded-md px-2 py-1 text-xs font-semibold transition-colors ${
                      timeRange === d
                        ? 'bg-[var(--primary)] text-[var(--primary-foreground)]'
                        : 'text-[var(--muted-foreground)] hover:text-[var(--foreground)]'
                    }`}
                  >
                    {d}天
                  </button>
                ))}
              </div>
            )}
            <KpiPill label="共" value={total} />
            <KpiPill label="本页 Token" value={formatNumber(pageTotals.tokens)} />
            <KpiPill
              label="本页模型/工具"
              value={`${formatNumber(pageTotals.calls)}/${formatNumber(pageTotals.tools)}`}
            />
            <Button
              variant="outline"
              size="sm"
              className="gap-1.5"
              onClick={() => void conversationsQuery.refetch()}
              disabled={conversationsQuery.isFetching}
            >
              {conversationsQuery.isFetching ? (
                <Loader2 size={14} className="animate-spin" />
              ) : (
                <RefreshCw size={14} />
              )}
              刷新
            </Button>
          </>
        }
      />

      {conversationsQuery.isError ? (
        <ErrorBanner
          message={(conversationsQuery.error as Error).message || '对话数据加载失败'}
        />
      ) : null}

      {showAnalytics && (
        <div className="flex items-center gap-3">
          <ChatAnalytics timeRange={timeRange} />
        </div>
      )}

      <section className="admin-surface-card">
        <div className="flex flex-col gap-2.5 border-b border-[var(--border-subtle)] px-5 py-4 lg:flex-row lg:items-center lg:justify-between">
          <div>
            <p className="text-[11px] font-semibold uppercase tracking-[0.08em] text-[var(--foreground)]">
              会话目录
            </p>
            <h3 className="mt-1 text-base font-semibold tracking-tight text-[var(--foreground)]">
              按用户、摘要或 Session 检索
            </h3>
          </div>
          <div className="relative lg:w-[380px]">
            <Search
              className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[var(--muted-foreground)]"
              size={16}
            />
            <Input
              value={searchInput}
              onChange={(event) => setSearchInput(event.target.value)}
              placeholder="搜索用户、邮箱、Session 或摘要"
              className="pl-9"
            />
          </div>
        </div>

        <DataTable
          columns={columns}
          data={items}
          isLoading={conversationsQuery.isLoading}
          skeletonRows={8}
          emptyState={
            <div className="flex flex-col items-center justify-center py-8">
              <div className="mb-3 flex h-12 w-12 items-center justify-center rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-1)] text-[var(--muted-foreground)] shadow-sm">
                <MessageSquare size={20} />
              </div>
              <p className="text-sm font-semibold text-[var(--muted-foreground)]">没有找到会话记录</p>
              <p className="mt-1 text-xs font-medium text-[var(--muted-foreground)]">新的会话会自动汇总到这里</p>
            </div>
          }
        />

        <Pagination
          currentPage={currentPage}
          totalPages={totalPages}
          onPageChange={setCurrentPage}
          totalLabel={`共 ${total} 条`}
        />
      </section>

      {detailSessionId && (
        <ConversationDetailDialog
          sessionId={detailSessionId}
          onClose={() => setDetailSessionId(null)}
        />
      )}

      <AlertDialog open={deletingId !== null} onOpenChange={(next) => !next && setDeletingId(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>删除会话</AlertDialogTitle>
            <AlertDialogDescription>
              确认删除这条会话及其统计记录？该操作不可撤销。
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={deleteMutation.isPending}>取消</AlertDialogCancel>
            <AlertDialogAction
              className="bg-rose-600 text-white hover:bg-rose-600/90"
              disabled={deleteMutation.isPending}
              onClick={(event) => {
                event.preventDefault();
                if (deletingId) deleteMutation.mutate(deletingId);
              }}
            >
              {deleteMutation.isPending ? <Loader2 size={14} className="animate-spin" /> : null}
              确认删除
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
};

// 保留类型引用，避免未使用告警
export type { AdminConversationDetail };
