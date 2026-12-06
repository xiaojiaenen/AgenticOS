/**
 * 用户侧知识库管理：创建自己的知识库、上传文档、搜索测试。
 *
 * 术语上只区分「我的知识库」与「共享知识库」，不暴露 scope（后端内部兼容字段）。
 * 创建时只提交 name / slug / description，并固定 visibility=private（仅创建者可见）。
 */
import { useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { motion } from 'motion/react';
import {
  ArrowLeft,
  BookOpen,
  FileText,
  FolderOpen,
  Loader2,
  Plus,
  RefreshCcw,
  RotateCw,
  Search,
  Trash2,
  Upload,
} from 'lucide-react';
import { toast } from 'sonner';
import { Button } from '@/components/shadcn/button';
import { Input } from '@/components/shadcn/input';
import { Label } from '@/components/shadcn/label';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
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
import { Pagination } from '@/components/admin/Pagination';
import {
  createKnowledgeBase,
  deleteDocument,
  deleteKnowledgeBase,
  getDocuments,
  getKnowledgeBases,
  recompileDocument,
  searchKnowledgeBase,
  uploadDocument,
  type KBDocument,
  type KnowledgeBase,
  type SearchResult,
} from '@/services/knowledgeService';
import { getStoredUser } from '@/services/authTokenStore';
import { toastError } from '@/lib/errors';
import { cn } from '@/lib/utils';

const PAGE_SIZE = 10;
const BASES_KEY = ['knowledge', 'bases'] as const;

function relativeTime(value?: string | null): string {
  if (!value) return '—';
  const ts = Date.parse(value);
  if (Number.isNaN(ts)) return '—';
  const diff = Date.now() - ts;
  const min = Math.floor(diff / 60000);
  if (min < 1) return '刚刚';
  if (min < 60) return `${min} 分钟前`;
  const hours = Math.floor(min / 60);
  if (hours < 24) return `${hours} 小时前`;
  const days = Math.floor(hours / 24);
  if (days < 30) return `${days} 天前`;
  const months = Math.floor(days / 30);
  if (months < 12) return `${months} 个月前`;
  return `${Math.floor(months / 12)} 年前`;
}

function formatSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

const DOC_STATUS_LABEL: Record<KBDocument['status'], string> = {
  pending: '待编译',
  compiling: '编译中',
  compiled: '已编译',
  failed: '失败',
};

/** 可见性展示：scope 是后端内部兼容字段，用户侧只用 visibility 描述「谁能看到」。 */
function visibilityLabel(visibility: KnowledgeBase['visibility']): string {
  const map: Record<KnowledgeBase['visibility'], string> = {
    private: '仅自己',
    public: '所有人可见',
    restricted: '指定成员',
  };
  return map[visibility] ?? '仅自己';
}

function StatusPill({ status }: { status: KBDocument['status'] }) {
  const tone =
    status === 'compiled'
      ? 'text-emerald-600 bg-emerald-500/10 dark:text-emerald-400'
      : status === 'failed'
        ? 'text-rose-600 bg-rose-500/10 dark:text-rose-400'
        : status === 'pending'
          ? 'text-amber-600 bg-amber-500/10 dark:text-amber-400'
          : 'text-sky-600 bg-sky-500/10 dark:text-sky-400';
  return (
    <span className={cn('whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-medium', tone)}>
      {DOC_STATUS_LABEL[status] ?? status}
    </span>
  );
}

function KBCard({
  kb,
  mine,
  onEnter,
  onDelete,
  deleting,
}: {
  kb: KnowledgeBase;
  mine: boolean;
  onEnter: () => void;
  onDelete: () => void;
  deleting: boolean;
}) {
  return (
    <div className="aos-glass-surface aos-surface-interactive flex flex-col justify-between gap-3.5 rounded-xl p-4">
      <div>
        <div className="flex items-start justify-between gap-2">
          <span className="aos-icon-badge aos-tone-sky h-9 w-9 !rounded-xl">
            <BookOpen size={17} />
          </span>
          <span className="rounded-full bg-[var(--surface-2)] px-2 py-0.5 text-[10.5px] font-medium text-[var(--muted-foreground)]">
            {visibilityLabel(kb.visibility)}
          </span>
        </div>
        <h3
          className="mt-3 truncate text-[15px] font-semibold text-[var(--foreground)]"
          title={kb.name}
        >
          {kb.name}
        </h3>
        <p className="mt-0.5 truncate font-mono text-[11px] text-[var(--muted-foreground)]">
          {kb.slug}
        </p>
        {kb.description && (
          <p className="mt-2 line-clamp-2 text-xs leading-relaxed text-[var(--muted-foreground)]">
            {kb.description}
          </p>
        )}
        <div className="mt-2.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-[var(--muted-foreground)]">
          <span>{kb.document_count ?? 0} 篇文档</span>
          <span>创建于 {relativeTime(kb.created_at)}</span>
        </div>
      </div>

      <div className="flex items-center justify-between gap-2 border-t border-[var(--border-subtle)] pt-3">
        <Button size="sm" className="gap-1.5" onClick={onEnter}>
          <FolderOpen size={14} />
          进入
        </Button>
        {mine && (
          <button
            type="button"
            disabled={deleting}
            onClick={onDelete}
            title="删除知识库"
            className="inline-flex items-center gap-1 border-0 bg-transparent text-xs font-medium text-[var(--muted-foreground)] transition-colors hover:text-rose-500 disabled:opacity-50 cursor-pointer"
          >
            {deleting ? <Loader2 size={13} className="animate-spin" /> : <Trash2 size={13} />}
            删除
          </button>
        )}
      </div>
    </div>
  );
}

export function KnowledgePage() {
  const queryClient = useQueryClient();
  const [user] = useState(() => getStoredUser());

  const [selectedKb, setSelectedKb] = useState<KnowledgeBase | null>(null);
  const [docPage, setDocPage] = useState(1);
  const [createOpen, setCreateOpen] = useState(false);
  const [nameInput, setNameInput] = useState('');
  const [slugInput, setSlugInput] = useState('');
  const [descInput, setDescInput] = useState('');
  const [nameError, setNameError] = useState('');
  const [deletingKb, setDeletingKb] = useState<KnowledgeBase | null>(null);
  const [deletingDoc, setDeletingDoc] = useState<KBDocument | null>(null);
  const [uploading, setUploading] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');
  const [searchResults, setSearchResults] = useState<SearchResult[] | null>(null);
  const [searching, setSearching] = useState(false);

  const basesQuery = useQuery({
    queryKey: BASES_KEY,
    queryFn: getKnowledgeBases,
    refetchOnWindowFocus: false,
  });

  const docsQuery = useQuery({
    queryKey: ['knowledge', 'documents', selectedKb?.id, docPage],
    queryFn: () => getDocuments(selectedKb!.id, PAGE_SIZE, (docPage - 1) * PAGE_SIZE),
    enabled: selectedKb !== null,
    refetchOnWindowFocus: false,
  });

  const docs = docsQuery.data?.items ?? [];
  const docTotal = docsQuery.data?.total ?? 0;

  const { myBases, sharedBases } = useMemo(() => {
    const all = basesQuery.data ?? [];
    return {
      myBases: all.filter((kb) => kb.owner_id === user?.id),
      sharedBases: all.filter((kb) => kb.owner_id !== user?.id),
    };
  }, [basesQuery.data, user?.id]);

  const invalidateAll = () => {
    void queryClient.invalidateQueries({ queryKey: BASES_KEY });
    void queryClient.invalidateQueries({ queryKey: ['knowledge', 'documents'] });
  };

  const createMutation = useMutation({
    mutationFn: (payload: { name: string; slug?: string; description?: string }) =>
      createKnowledgeBase({ ...payload, visibility: 'private' }),
    onSuccess: () => {
      toast.success('知识库已创建，现在可以上传文档了');
      setCreateOpen(false);
      setNameInput('');
      setSlugInput('');
      setDescInput('');
      setNameError('');
      invalidateAll();
    },
    onError: (err: Error) => toast.error(toastError(err, '创建失败')),
  });

  const deleteKbMutation = useMutation({
    mutationFn: (id: number) => deleteKnowledgeBase(id),
    onSuccess: (_data, id) => {
      toast.success('知识库已删除');
      setDeletingKb(null);
      if (selectedKb?.id === id) setSelectedKb(null);
      invalidateAll();
    },
    onError: (err: Error) => toast.error(toastError(err, '删除失败')),
  });

  const uploadMutation = useMutation({
    mutationFn: ({ kbId, file }: { kbId: number; file: File }) => uploadDocument(kbId, file),
    onSuccess: () => {
      toast.success('文档已上传，正在后台编译');
      invalidateAll();
    },
    onError: (err: Error) => toast.error(toastError(err, '上传失败')),
  });

  const recompileMutation = useMutation({
    mutationFn: ({ kbId, docId }: { kbId: number; docId: number }) =>
      recompileDocument(kbId, docId),
    onSuccess: () => {
      toast.success('已提交重新编译，请稍后刷新查看结果');
      void queryClient.invalidateQueries({ queryKey: ['knowledge', 'documents'] });
      // 编译是异步任务，延迟再拉一次让状态尽快落地
      window.setTimeout(() => {
        void queryClient.invalidateQueries({ queryKey: ['knowledge', 'documents'] });
      }, 3000);
    },
    onError: (err: Error) => toast.error(toastError(err, '重新编译失败')),
  });

  const deleteDocMutation = useMutation({
    mutationFn: ({ kbId, docId }: { kbId: number; docId: number }) => deleteDocument(kbId, docId),
    onSuccess: () => {
      toast.success('文档已删除');
      setDeletingDoc(null);
      invalidateAll();
    },
    onError: (err: Error) => toast.error(toastError(err, '删除失败')),
  });

  const handleCreate = () => {
    const name = nameInput.trim();
    if (!name) {
      setNameError('请填写知识库名称');
      return;
    }
    setNameError('');
    createMutation.mutate({
      name,
      slug: slugInput.trim() || undefined,
      description: descInput.trim() || undefined,
    });
  };

  const handleEnter = (kb: KnowledgeBase) => {
    setSelectedKb(kb);
    setDocPage(1);
    setSearchQuery('');
    setSearchResults(null);
  };

  const handleUpload = async (files: File[]) => {
    if (!selectedKb || uploading || files.length === 0) return;
    setUploading(true);
    try {
      for (const file of files) {
        try {
          await uploadMutation.mutateAsync({ kbId: selectedKb.id, file });
        } catch {
          // 错误 toast 已在 mutation 里给出，停止后续文件避免连环失败
          break;
        }
      }
    } finally {
      setUploading(false);
    }
  };

  const handleSearch = async () => {
    const query = searchQuery.trim();
    if (!selectedKb || !query || searching) return;
    setSearching(true);
    try {
      const results = await searchKnowledgeBase(selectedKb.id, query);
      setSearchResults(results);
      if (results.length === 0) toast.info('没有找到相关内容，换个说法试试');
    } catch (err) {
      toast.error(toastError(err, '搜索失败'));
      setSearchResults(null);
    } finally {
      setSearching(false);
    }
  };

  const renderGrid = (items: KnowledgeBase[], mine: boolean) => (
    <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
      {items.map((kb) => (
        <KBCard
          key={kb.id}
          kb={kb}
          mine={mine}
          onEnter={() => handleEnter(kb)}
          onDelete={() => setDeletingKb(kb)}
          deleting={deleteKbMutation.isPending && deleteKbMutation.variables === kb.id}
        />
      ))}
    </div>
  );

  return (
    <motion.div
      key="knowledge"
      initial={false}
      exit={{ opacity: 0, y: -6 }}
      transition={{ duration: 0.2, ease: [0.22, 1, 0.36, 1] }}
      className="relative h-full w-full overflow-y-auto px-1 pb-14 font-sans text-[var(--foreground)] sm:px-3"
    >
      <main id="main-content" className="mx-auto w-full max-w-[1140px] px-1 sm:px-4">
        {selectedKb ? (
          /* ----------------------------- 知识库详情 ----------------------------- */
          <div className="space-y-5 pt-1">
            <div className="aos-glass-surface rounded-xl border border-[var(--border-subtle)] p-5">
              <button
                type="button"
                onClick={() => setSelectedKb(null)}
                className="inline-flex items-center gap-1.5 border-0 bg-transparent p-0 text-xs font-medium text-[var(--muted-foreground)] transition-colors hover:text-[var(--foreground)] cursor-pointer"
              >
                <ArrowLeft size={14} />
                返回知识库列表
              </button>
              <div className="mt-3 flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <h1 className="truncate text-xl font-bold tracking-tight text-[var(--foreground)]">
                    {selectedKb.name}
                  </h1>
                  <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-[var(--muted-foreground)]">
                    <span className="font-mono">{selectedKb.slug}</span>
                    <span>· {visibilityLabel(selectedKb.visibility)}</span>
                    <span>· {selectedKb.document_count ?? 0} 篇文档</span>
                    <span>· 创建于 {relativeTime(selectedKb.created_at)}</span>
                  </div>
                  {selectedKb.description && (
                    <p className="mt-2 text-sm leading-relaxed text-[var(--muted-foreground)]">
                      {selectedKb.description}
                    </p>
                  )}
                </div>
                <button
                  type="button"
                  onClick={() => void docsQuery.refetch()}
                  disabled={docsQuery.isFetching}
                  aria-label="刷新文档列表"
                  className="aos-pill-btn !p-1.5"
                >
                  {docsQuery.isFetching ? (
                    <Loader2 size={14} className="animate-spin" />
                  ) : (
                    <RefreshCcw size={14} />
                  )}
                </button>
              </div>
            </div>

            {/* 搜索测试 */}
            <section className="aos-glass-surface rounded-xl border border-[var(--border-subtle)] p-5">
              <div className="flex items-center gap-2.5">
                <span className="aos-icon-badge aos-tone-teal h-8 w-8 !rounded-lg">
                  <Search size={15} />
                </span>
                <div>
                  <h2 className="text-sm font-semibold text-[var(--foreground)]">搜索测试</h2>
                  <p className="text-[11px] text-[var(--muted-foreground)]">
                    试试 AI 能从这些文档里找到什么
                  </p>
                </div>
              </div>
              <div className="mt-3 flex gap-2">
                <Input
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') void handleSearch();
                  }}
                  placeholder="输入一个问题或关键词..."
                  aria-label="搜索知识库内容"
                  className="flex-1"
                />
                <Button
                  size="sm"
                  className="gap-1.5"
                  onClick={() => void handleSearch()}
                  disabled={searching || !searchQuery.trim()}
                >
                  {searching ? <Loader2 size={14} className="animate-spin" /> : <Search size={14} />}
                  搜索
                </Button>
              </div>
              {searchResults !== null && (
                <div className="mt-3 space-y-2 border-t border-[var(--border-subtle)] pt-3">
                  {searchResults.length === 0 ? (
                    <p className="py-3 text-center text-xs text-[var(--muted-foreground)]">
                      没有找到相关内容
                    </p>
                  ) : (
                    searchResults.map((result) => (
                      <div
                        key={result.page_id}
                        className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-1)] p-3"
                      >
                        <div className="flex items-start justify-between gap-2">
                          <p className="truncate text-[13px] font-medium text-[var(--foreground)]">
                            {result.title}
                          </p>
                          <span className="shrink-0 rounded-full bg-[var(--surface-2)] px-2 py-0.5 font-mono text-[10.5px] tabular-nums text-[var(--muted-foreground)]">
                            {Math.round(result.score * 100)}% 相关
                          </span>
                        </div>
                        <p className="mt-1.5 line-clamp-2 text-xs leading-relaxed text-[var(--muted-foreground)]">
                          {result.snippet || result.content}
                        </p>
                        {result.source_titles && result.source_titles.length > 0 && (
                          <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                            <span className="text-[10px] font-semibold uppercase tracking-[0.1em] text-[var(--muted-foreground)]">来源</span>
                            {result.source_titles.map((t) => (
                              <span key={t} className="rounded-full border border-[var(--border-subtle)] bg-[var(--surface-2)] px-2 py-0.5 text-[10.5px] text-[var(--foreground)]">《{t}》</span>
                            ))}
                          </div>
                        )}
                        {result.matched_by && result.matched_by.length > 0 && (
                          <div className="mt-2 flex flex-wrap gap-1.5">
                            {result.matched_by.map((ch) => (
                              <span
                                key={ch}
                                className="rounded bg-[var(--surface-2)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--muted-foreground)]"
                              >
                                {ch}
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    ))
                  )}
                </div>
              )}
            </section>

            {/* 文档列表 */}
            <section className="aos-glass-surface rounded-xl border border-[var(--border-subtle)] p-5">
              <div className="flex items-center gap-2.5">
                <span className="aos-icon-badge aos-tone-amber h-8 w-8 !rounded-lg">
                  <FileText size={15} />
                </span>
                <div>
                  <h2 className="text-sm font-semibold text-[var(--foreground)]">文档</h2>
                  <p className="text-[11px] text-[var(--muted-foreground)]">
                    支持 PDF / Word / Markdown / HTML / 文本，上传后自动编译
                  </p>
                </div>
              </div>

              <label
                className={cn(
                  'mt-3 flex items-center justify-center gap-2 rounded-xl border border-dashed border-[var(--border-medium)] bg-[var(--surface-1)] py-6 text-sm font-medium text-[var(--foreground)] transition-colors',
                  uploading
                    ? 'cursor-not-allowed opacity-60'
                    : 'cursor-pointer hover:border-[var(--primary)] hover:text-[var(--primary)]',
                )}
              >
                {uploading ? (
                  <Loader2 size={16} className="animate-spin" />
                ) : (
                  <Upload size={16} />
                )}
                {uploading ? '上传中…' : '点击上传文档（可多选）'}
                <input
                  type="file"
                  className="hidden"
                  accept=".pdf,.docx,.md,.markdown,.html,.htm,.txt"
                  multiple
                  disabled={uploading}
                  onChange={(e) => {
                    const files = Array.from(e.target.files ?? []);
                    e.target.value = '';
                    if (files.length > 0) void handleUpload(files);
                  }}
                />
              </label>

              {docsQuery.isLoading ? (
                <div className="mt-4 space-y-2">
                  {Array.from({ length: 3 }).map((_, i) => (
                    <div
                      key={i}
                      className="h-14 w-full animate-pulse rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-2)]"
                    />
                  ))}
                </div>
              ) : docsQuery.isError ? (
                <div className="mt-4 rounded-lg border border-rose-500/30 p-4 text-center">
                  <p className="text-xs font-medium text-rose-600 dark:text-rose-400">
                    文档列表加载失败：
                    {docsQuery.error instanceof Error ? docsQuery.error.message : '请稍后重试'}
                  </p>
                  <Button
                    size="sm"
                    variant="outline"
                    className="mt-2"
                    onClick={() => void docsQuery.refetch()}
                  >
                    重新加载
                  </Button>
                </div>
              ) : docs.length === 0 ? (
                <div className="mt-4 flex flex-col items-center gap-2 py-8 text-center">
                  <FileText size={28} className="text-[var(--muted-foreground)]/50" />
                  <p className="text-sm font-medium text-[var(--foreground)]">还没有文档</p>
                  <p className="max-w-sm text-xs leading-relaxed text-[var(--muted-foreground)]">
                    上传文档后，AI 就能基于其中的内容回答问题
                  </p>
                </div>
              ) : (
                <div className="mt-4 space-y-2">
                  {docs.map((doc) => (
                    <div
                      key={doc.id}
                      className="flex items-center justify-between gap-3 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-1)] p-3"
                    >
                      <div className="flex min-w-0 items-center gap-3">
                        <FileText size={16} className="shrink-0 text-[var(--muted-foreground)]" />
                        <div className="min-w-0">
                          <p className="truncate text-[13px] font-medium text-[var(--foreground)]">
                            {doc.title}
                          </p>
                          <p className="text-[11px] text-[var(--muted-foreground)]">
                            {doc.file_type?.toUpperCase() || 'FILE'} · {formatSize(doc.file_size)} ·{' '}
                            {relativeTime(doc.created_at)}
                          </p>
                          {doc.status === 'failed' && doc.error_message && (
                            <p
                              className="mt-1 truncate text-[11px] text-rose-500"
                              title={doc.error_message}
                            >
                              失败原因：{doc.error_message}
                            </p>
                          )}
                        </div>
                      </div>
                      <div className="flex shrink-0 items-center gap-2">
                        <StatusPill status={doc.status} />
                        {(doc.status === 'failed' || doc.status === 'pending') && (
                          <button
                            type="button"
                            disabled={recompileMutation.isPending}
                            onClick={() =>
                              recompileMutation.mutate({ kbId: selectedKb.id, docId: doc.id })
                            }
                            title="重新编译"
                            aria-label={`重新编译 ${doc.title}`}
                            className="rounded-lg p-1.5 text-[var(--muted-foreground)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--foreground)] disabled:opacity-50 cursor-pointer"
                          >
                            <RotateCw
                              size={14}
                              className={cn(
                                recompileMutation.isPending &&
                                  recompileMutation.variables?.docId === doc.id &&
                                  'animate-spin',
                              )}
                            />
                          </button>
                        )}
                        <button
                          type="button"
                          onClick={() => setDeletingDoc(doc)}
                          title="删除文档"
                          aria-label={`删除文档 ${doc.title}`}
                          className="rounded-lg p-1.5 text-[var(--muted-foreground)] transition-colors hover:bg-rose-500/10 hover:text-rose-500 cursor-pointer"
                        >
                          <Trash2 size={14} />
                        </button>
                      </div>
                    </div>
                  ))}
                  {docTotal > PAGE_SIZE && (
                    <Pagination
                      currentPage={docPage}
                      totalPages={Math.max(1, Math.ceil(docTotal / PAGE_SIZE))}
                      onPageChange={setDocPage}
                      totalLabel={`共 ${docTotal} 篇`}
                    />
                  )}
                </div>
              )}
            </section>
          </div>
        ) : (
          /* ----------------------------- 知识库列表 ----------------------------- */
          <div className="space-y-6 pt-1">
            <div className="aos-hero-banner mb-1 flex flex-wrap items-center justify-between gap-4 rounded-xl border border-[var(--border-subtle)] p-6">
              <div className="flex items-center gap-3.5">
                <span className="aos-icon-badge aos-tone-teal h-11 w-11 !rounded-2xl">
                  <BookOpen size={20} />
                </span>
                <div>
                  <h1 className="text-xl font-bold tracking-tight text-[var(--foreground)] sm:text-2xl">
                    我的知识库
                  </h1>
                  <p className="mt-0.5 text-xs text-[var(--muted-foreground)] sm:text-sm">
                    知识库让 AI 能基于你的文档回答问题
                  </p>
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => void basesQuery.refetch()}
                  disabled={basesQuery.isFetching}
                  aria-label="刷新知识库列表"
                  className="aos-pill-btn !p-1.5"
                >
                  {basesQuery.isFetching ? (
                    <Loader2 size={14} className="animate-spin" />
                  ) : (
                    <RefreshCcw size={14} />
                  )}
                </button>
                <Button
                  size="sm"
                  className="gap-1.5"
                  onClick={() => {
                    setNameInput('');
                    setSlugInput('');
                    setDescInput('');
                    setNameError('');
                    setCreateOpen(true);
                  }}
                >
                  <Plus size={14} />
                  新建知识库
                </Button>
              </div>
            </div>

            {basesQuery.isLoading ? (
              <div className="flex h-48 items-center justify-center">
                <Loader2 className="animate-spin text-[var(--muted-foreground)]" />
              </div>
            ) : basesQuery.isError ? (
              <div className="aos-glass-surface flex h-56 flex-col items-center justify-center gap-3 rounded-xl border border-rose-500/30 text-center">
                <p className="text-sm font-medium text-rose-600 dark:text-rose-400">
                  知识库加载失败：
                  {basesQuery.error instanceof Error ? basesQuery.error.message : '请稍后重试'}
                </p>
                <Button size="sm" variant="outline" onClick={() => void basesQuery.refetch()}>
                  重新加载
                </Button>
              </div>
            ) : (
              <>
                <section className="space-y-3">
                  <h2 className="text-sm font-semibold text-[var(--foreground)]">
                    我的知识库
                    <span className="ml-2 font-normal text-[var(--muted-foreground)]">
                      {myBases.length}
                    </span>
                  </h2>
                  {myBases.length === 0 ? (
                    <div className="aos-glass-surface flex flex-col items-center justify-center gap-2 rounded-xl border border-dashed border-[var(--border-subtle)] py-14 text-center">
                      <BookOpen size={30} className="text-[var(--muted-foreground)]/50" />
                      <p className="text-sm font-medium text-[var(--foreground)]">还没有自己的知识库</p>
                      <p className="max-w-sm text-xs leading-relaxed text-[var(--muted-foreground)]">
                        新建一个知识库并上传文档，之后在对话中就能引用这些资料
                      </p>
                      <Button
                        size="sm"
                        className="mt-2 gap-1.5"
                        onClick={() => setCreateOpen(true)}
                      >
                        <Plus size={14} />
                        新建知识库
                      </Button>
                    </div>
                  ) : (
                    renderGrid(myBases, true)
                  )}
                </section>

                {sharedBases.length > 0 && (
                  <section className="space-y-3">
                    <h2 className="text-sm font-semibold text-[var(--foreground)]">
                      共享知识库
                      <span className="ml-2 font-normal text-[var(--muted-foreground)]">
                        {sharedBases.length}
                      </span>
                    </h2>
                    {renderGrid(sharedBases, false)}
                  </section>
                )}
              </>
            )}
          </div>
        )}
      </main>

      {/* 新建知识库弹窗：只暴露 name / slug / description，归属交给后端 */}
      <Dialog
        open={createOpen}
        onOpenChange={(next) => {
          setCreateOpen(next);
          if (!next) setNameError('');
        }}
      >
        <DialogContent className="sm:max-w-xl">
          <DialogHeader>
            <DialogTitle>新建知识库</DialogTitle>
            <DialogDescription>
              创建一个属于你的知识库，上传文档后 AI 就能基于这些文档回答问题。
            </DialogDescription>
          </DialogHeader>
          <form
            onSubmit={(event) => {
              event.preventDefault();
              handleCreate();
            }}
            className="space-y-3"
          >
            <div className="space-y-1.5">
              <Label htmlFor="kb-name">名称 *</Label>
              <Input
                id="kb-name"
                autoFocus
                maxLength={64}
                placeholder="例如：产品手册"
                value={nameInput}
                onChange={(e) => {
                  setNameInput(e.target.value);
                  if (nameError) setNameError('');
                }}
              />
              {nameError && <p className="text-xs font-medium text-rose-600">{nameError}</p>}
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="kb-slug">
                Slug
                <span className="ml-1 text-xs font-normal text-[var(--muted-foreground)]">
                  （选填，留空自动生成）
                </span>
              </Label>
              <Input
                id="kb-slug"
                maxLength={64}
                placeholder="例如：product-manual"
                value={slugInput}
                onChange={(e) => setSlugInput(e.target.value)}
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="kb-description">描述</Label>
              <textarea
                id="kb-description"
                rows={3}
                maxLength={500}
                placeholder="简要说明这个知识库里放了什么"
                value={descInput}
                onChange={(e) => setDescInput(e.target.value)}
                className="w-full resize-none rounded-md border border-[var(--border-subtle)] bg-[var(--surface-1)] px-3 py-2 text-sm text-[var(--foreground)] outline-none transition focus-visible:border-[var(--ring)] focus-visible:ring-[3px] focus-visible:ring-[var(--ring-halo)]"
              />
            </div>
            <DialogFooter>
              <Button
                type="button"
                variant="outline"
                onClick={() => setCreateOpen(false)}
                disabled={createMutation.isPending}
              >
                取消
              </Button>
              <Button type="submit" disabled={createMutation.isPending}>
                {createMutation.isPending && <Loader2 size={14} className="animate-spin" />}
                创建
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      {/* 删除知识库二次确认 */}
      <AlertDialog open={deletingKb !== null} onOpenChange={(next) => !next && setDeletingKb(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>删除「{deletingKb?.name}」？</AlertDialogTitle>
            <AlertDialogDescription>
              知识库中的文档与索引会一并删除，且无法恢复。
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={deleteKbMutation.isPending}>取消</AlertDialogCancel>
            <AlertDialogAction
              className="bg-rose-600 text-white hover:bg-rose-600/90"
              disabled={deleteKbMutation.isPending}
              onClick={(event) => {
                event.preventDefault();
                if (deletingKb) deleteKbMutation.mutate(deletingKb.id);
              }}
            >
              {deleteKbMutation.isPending && <Loader2 size={14} className="animate-spin" />}
              确认删除
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      {/* 删除文档二次确认 */}
      <AlertDialog open={deletingDoc !== null} onOpenChange={(next) => !next && setDeletingDoc(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>删除文档「{deletingDoc?.title}」？</AlertDialogTitle>
            <AlertDialogDescription>
              该文档及其生成的索引会被移除，知识库中的其他文档不受影响。
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={deleteDocMutation.isPending}>取消</AlertDialogCancel>
            <AlertDialogAction
              className="bg-rose-600 text-white hover:bg-rose-600/90"
              disabled={deleteDocMutation.isPending}
              onClick={(event) => {
                event.preventDefault();
                if (deletingDoc && selectedKb) {
                  deleteDocMutation.mutate({ kbId: selectedKb.id, docId: deletingDoc.id });
                }
              }}
            >
              {deleteDocMutation.isPending && <Loader2 size={14} className="animate-spin" />}
              确认删除
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </motion.div>
  );
}

export default KnowledgePage;
