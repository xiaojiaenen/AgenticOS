/**
 * 知识库管理：TanStack Query 数据层 + TanStack Table
 * + react-hook-form/zod 表单 + shadcn Select/Dialog/AlertDialog/Tabs。
 * 功能：知识库列表（创建/删除）、文档上传管理、Wiki 浏览、搜索测试、审核队列、知识图谱。
 * 后端 API 不变（services/knowledgeService.ts）。
 * 页面骨架与状态编排；弹窗 / Tab 面板拆分至同目录子文件。
 */
import * as React from 'react';
import type { ColumnDef } from '@tanstack/react-table';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import {
  AlertCircle,
  BookOpen,
  ChevronLeft,
  Database,
  Eye,
  FileText,
  Loader2,
  Plus,
  Search,
  Trash2,
  Users,
} from 'lucide-react';
import { DataTable } from './data-table';
import { EmptyState } from '@/components/ui/EmptyState';
import { AdminPageHeader, ErrorBanner, StatusPill } from './shared';
import { Button } from '@/components/shadcn/button';
import { Tabs, TabsList, TabsTrigger } from '@/components/shadcn/tabs';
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
import {
  KnowledgeBase,
  WikiPage,
  deleteDocument,
  deleteKnowledgeBase,
  getDocuments,
  recompileDocument,
  getKnowledgeBases,
  getWikiPages,
  getWikiPageDetail,
  searchKnowledgeBase,
  uploadDocument,
  type SearchResult,
} from '@/services/knowledgeService';
import { CreateKBDialog } from './KnowledgeCreateDialog';
import { ReviewQueue } from './KnowledgeReviewQueue';
import { KnowledgeGraph } from './KnowledgeGraph';
import { KnowledgeDocumentsTab } from './KnowledgeDocumentsTab';
import { KnowledgeWikiTab } from './KnowledgeWikiTab';
import { KnowledgeSearchTab } from './KnowledgeSearchTab';
import { KnowledgeACLTab } from './KnowledgeACLTab';
import { getStoredUser } from '@/services/authTokenStore';
import { usePermission } from '../../hooks/usePermission';
import { scopeLabel, type DetailTab } from './knowledgeHelpers';
import { toastError } from '../../lib/errors';

export function KnowledgeManagement() {
  const queryClient = useQueryClient();

  const [view, setView] = React.useState<'list' | 'detail'>('list');
  const [selectedKB, setSelectedKB] = React.useState<KnowledgeBase | null>(null);
  const [createOpen, setCreateOpen] = React.useState(false);
  const [deletingKB, setDeletingKB] = React.useState<KnowledgeBase | null>(null);
  const [deletingDoc, setDeletingDoc] = React.useState<{ docId: number; title: string } | null>(null);
  const [detailTab, setDetailTab] = React.useState<DetailTab>('documents');
  const [selectedPage, setSelectedPage] = React.useState<WikiPage | null>(null);
  const [searchQuery, setSearchQuery] = React.useState('');
  const [searchResults, setSearchResults] = React.useState<SearchResult[]>([]);
  // 文档 / Wiki 服务端分页（当前页从 1 起）
  const [docsPage, setDocsPage] = React.useState(1);
  const [wikiPage, setWikiPage] = React.useState(1);
  const PAGE_SIZE = 10;

  const kbsQuery = useQuery({
    queryKey: ['admin', 'kbs'],
    queryFn: getKnowledgeBases,
  });
  const knowledgeBases = kbsQuery.data ?? [];

  // 与后端 ACL 判定对齐：kb:acl 全局点 / owner / 被显式授权者都能管。
  // 不再硬编码 role === 'admin'（superadmin 与自定义管理角色会被漏掉），
  // 且用 usePermission 响应式订阅，矩阵改完立刻跟随。
  const currentUser = getStoredUser();
  const { can } = usePermission();
  const canManageSelectedKB = Boolean(
    selectedKB && (can('kb:acl') || currentUser?.id === selectedKB.owner_id),
  );

  const docsQuery = useQuery({
    queryKey: ['admin', 'kb-docs', selectedKB?.id, docsPage],
    queryFn: () => getDocuments(selectedKB!.id, PAGE_SIZE, (docsPage - 1) * PAGE_SIZE),
    enabled: view === 'detail' && selectedKB !== null,
    placeholderData: (prev) => prev, // 翻页时保留上一页，避免闪空
  });
  const wikiQuery = useQuery({
    queryKey: ['admin', 'kb-wiki', selectedKB?.id, wikiPage],
    queryFn: () => getWikiPages(selectedKB!.id, undefined, PAGE_SIZE, (wikiPage - 1) * PAGE_SIZE),
    enabled: view === 'detail' && selectedKB !== null,
    placeholderData: (prev) => prev,
  });

  const uploadMutation = useMutation({
    mutationFn: async (files: File[]) => {
      // 批量导入：逐个调用单文件接口，收集成功/失败，最后汇总提示。
      // 顺序而非并发 —— 并发会同时触发多个编译任务挤占 worker。
      const results: Array<{ name: string; ok: boolean; error?: string }> = [];
      for (const file of files) {
        try {
          await uploadDocument(selectedKB!.id, file);
          results.push({ name: file.name, ok: true });
        } catch (err) {
          results.push({
            name: file.name, ok: false,
            error: err instanceof Error ? err.message : String(err),
          });
        }
      }
      return results;
    },
    onSuccess: (results) => {
      const ok = results.filter((r) => r.ok).length;
      const failed = results.length - ok;
      if (failed === 0) {
        toast.success(`已导入 ${ok} 个文档`);
      } else {
        const names = results
          .filter((r) => !r.ok)
          .map((r) => r.name)
          .slice(0, 3)
          .join('、');
        toast.warning(
          `已导入 ${ok} 个，失败 ${failed} 个（${names}${failed > 3 ? '…' : ''}）`,
        );
      }
      void queryClient.invalidateQueries({ queryKey: ['admin', 'kb-docs'] });
      void queryClient.invalidateQueries({ queryKey: ['admin', 'kbs'] });
    },
    onError: (err: Error) => toast.error(toastError(err, '上传失败')),
  });

  const recompileMutation = useMutation({
    mutationFn: ({ kbId, docId }: { kbId: number; docId: number }) =>
      recompileDocument(kbId, docId),
    onSuccess: () => {
      toast.success('已重新提交编译');
      void docsQuery.refetch();
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : '重新编译失败'),
  });

  const deleteDocMutation = useMutation({
    mutationFn: ({ kbId, docId }: { kbId: number; docId: number }) => deleteDocument(kbId, docId),
    onSuccess: () => {
      toast.success('文档已删除');
      setDeletingDoc(null);
      void queryClient.invalidateQueries({ queryKey: ['admin', 'kb-docs'] });
      void queryClient.invalidateQueries({ queryKey: ['admin', 'kbs'] });
    },
    onError: (err: Error) => toast.error(toastError(err, '删除失败')),
  });

  const deleteKBMutation = useMutation({
    mutationFn: (kbId: number) => deleteKnowledgeBase(kbId),
    onSuccess: () => {
      toast.success('知识库已删除');
      setDeletingKB(null);
      if (selectedKB && deletingKB && selectedKB.id === deletingKB.id) {
        setView('list');
        setSelectedKB(null);
      }
      void queryClient.invalidateQueries({ queryKey: ['admin', 'kbs'] });
    },
    onError: (err: Error) => toast.error(toastError(err, '删除失败')),
  });

  const searchMutation = useMutation({
    mutationFn: (query: string) => searchKnowledgeBase(selectedKB!.id, query),
    onSuccess: (results) => setSearchResults(results),
    onError: (err: Error) => {
      // 失败时清空旧结果，避免把上一次的成功结果误当成当前查询的命中
      setSearchResults([]);
      toast.error(toastError(err, '搜索失败'));
    },
  });

  const openDetail = (kb: KnowledgeBase) => {
    setSelectedKB(kb);
    setView('detail');
    setDetailTab('documents');
    setSelectedPage(null);
    setSearchQuery('');
    setSearchResults([]);
  };

  const documents = docsQuery.data?.items ?? [];
  const wikiPages = wikiQuery.data?.items ?? [];
  const docsTotal = docsQuery.data?.total ?? 0;
  const wikiTotal = wikiQuery.data?.total ?? 0;

  const kbColumns = React.useMemo<ColumnDef<KnowledgeBase, unknown>[]>(
    () => [
      {
        id: 'name',
        header: '知识库',
        cell: ({ row }) => {
          const kb = row.original;
          return (
            <button
              type="button"
              onClick={() => openDetail(kb)}
              className="flex min-w-0 items-center gap-3 text-left"
            >
              <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-[var(--surface-2)] text-[var(--foreground)]">
                <BookOpen className="h-4 w-4" />
              </div>
              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  <span className="truncate text-sm font-semibold text-[var(--foreground)]">{kb.name}</span>
                  <span className="rounded-full bg-[var(--surface-2)] px-2 py-0.5 text-[10px] font-medium text-[var(--muted-foreground)]">
                    {scopeLabel(kb.scope)}
                  </span>
                </div>
                <p className="mt-0.5 max-w-[380px] truncate text-xs font-medium text-[var(--muted-foreground)]">
                  {kb.description || kb.purpose || '暂无描述'}
                </p>
              </div>
            </button>
          );
        },
      },
      {
        accessorKey: 'document_count',
        header: '文档',
        cell: ({ getValue }) => (
          <span className="text-sm font-semibold text-[var(--foreground)]">{Number(getValue())}</span>
        ),
      },
      {
        accessorKey: 'page_count',
        header: 'Wiki 页面',
        cell: ({ getValue }) => (
          <span className="text-sm font-semibold text-[var(--foreground)]">{Number(getValue())}</span>
        ),
      },
      {
        accessorKey: 'visibility',
        header: '可见性',
        cell: ({ getValue }) => {
          const map: Record<string, string> = { public: '公开', restricted: '受限', private: '私有' };
          return (
            <StatusPill tone={getValue() === 'public' ? 'active' : 'info'}>
              {map[String(getValue())] || String(getValue())}
            </StatusPill>
          );
        },
      },
      {
        accessorKey: 'is_active',
        header: '状态',
        cell: ({ getValue }) => (
          <StatusPill tone={getValue() ? 'active' : 'inactive'}>
            {getValue() ? '启用' : '停用'}
          </StatusPill>
        ),
      },
      {
        id: 'actions',
        header: () => <span className="block">操作</span>,
        enableSorting: false,
        cell: ({ row }) => (
          <div className="flex justify-end gap-1.5">
            <Button variant="outline" size="sm" onClick={() => openDetail(row.original)}>
              <Eye size={14} />
              详情
            </Button>
            <Button
              variant="ghost"
              size="icon-sm"
              className="text-rose-500 hover:bg-rose-50 hover:text-rose-600"
              onClick={() => setDeletingKB(row.original)}
              aria-label={`删除知识库 ${row.original.name}`}
            >
              <Trash2 size={15} />
            </Button>
          </div>
        ),
      },
    ],
    [],
  );

  return (
    <div className="space-y-3">
      <AdminPageHeader
        kicker="知识库"
        title={view === 'list' ? '知识库管理' : selectedKB?.name || ''}
        description={
          view === 'list'
            ? '管理组织知识库、文档和 Wiki 页面'
            : selectedKB
              ? `${scopeLabel(selectedKB.scope)} · ${selectedKB.page_count} 个 Wiki 页面`
              : undefined
        }
        actions={
          view === 'list' ? (
            <>
              <Button
                variant="outline"
                size="sm"
                onClick={() => void kbsQuery.refetch()}
                disabled={kbsQuery.isFetching}
                className="gap-1.5"
              >
                {kbsQuery.isFetching ? <Loader2 size={14} className="animate-spin" /> : null}
                刷新
              </Button>
              <Button size="sm" className="gap-1.5" onClick={() => setCreateOpen(true)}>
                <Plus size={14} />
                新建知识库
              </Button>
            </>
          ) : (
            <Button
              variant="outline"
              size="sm"
              className="gap-1.5"
              onClick={() => {
                setView('list');
                setSelectedKB(null);
              }}
            >
              <ChevronLeft size={14} />
              返回列表
            </Button>
          )
        }
      />

      {kbsQuery.isError && view === 'list' ? (
        <ErrorBanner message={toastError(kbsQuery.error, '加载失败')} onRetry={() => void kbsQuery.refetch()} />
      ) : null}

      {/* List View */}
      {view === 'list' && (
        <section className="admin-surface-card">
          <DataTable
            columns={kbColumns}
            data={knowledgeBases}
            pageSize={10}
            isLoading={kbsQuery.isLoading}
            emptyState={
              <EmptyState
                size="compact"
                icon={<Database className="size-4" />}
                title="还没有知识库"
                description="新建一个知识库并导入文档，智能体就能在回答时检索其中的内容。"
              />
            }
          />
        </section>
      )}

      {/* Detail View */}
      {view === 'detail' && selectedKB && (
        <div className="space-y-3">
          {docsQuery.isError || wikiQuery.isError ? (
            <ErrorBanner
              message={
                (docsQuery.error as Error | null)?.message ||
                (wikiQuery.error as Error | null)?.message ||
                '详情数据加载失败'
              }
            />
          ) : null}

          <Tabs value={detailTab} onValueChange={(v) => { setDetailTab(v as DetailTab); setSelectedPage(null); }}>
            <TabsList className="flex-wrap">
              <TabsTrigger value="documents" className="gap-1.5"><FileText className="h-3.5 w-3.5" />文档</TabsTrigger>
              <TabsTrigger value="wiki" className="gap-1.5"><BookOpen className="h-3.5 w-3.5" />Wiki 页面</TabsTrigger>
              <TabsTrigger value="search" className="gap-1.5"><Search className="h-3.5 w-3.5" />搜索测试</TabsTrigger>
              <TabsTrigger value="reviews" className="gap-1.5"><AlertCircle className="h-3.5 w-3.5" />审核队列</TabsTrigger>
              <TabsTrigger value="graph" className="gap-1.5"><Database className="h-3.5 w-3.5" />知识图谱</TabsTrigger>
              <TabsTrigger value="acl" className="gap-1.5"><Users className="h-3.5 w-3.5" />共享成员</TabsTrigger>
            </TabsList>
          </Tabs>

          {/* Documents Tab */}
          {detailTab === 'documents' && (
            <KnowledgeDocumentsTab
              documents={documents}
              total={docsTotal}
              page={docsPage}
              onPageChange={setDocsPage}
              isLoading={docsQuery.isLoading}
              isUploading={uploadMutation.isPending}
              onUpload={(files) => uploadMutation.mutate(files)}
              onDeleteDoc={setDeletingDoc}
              onRecompile={(docId) => recompileMutation.mutate({ kbId: selectedKB.id, docId })}
              recompiling={recompileMutation.isPending}
            />
          )}

          {/* Wiki Pages Tab */}
          {detailTab === 'wiki' && (
            <KnowledgeWikiTab
              pages={wikiPages}
              total={wikiTotal}
              page={wikiPage}
              onPageChange={setWikiPage}
              isLoading={wikiQuery.isLoading}
              selectedPage={selectedPage}
              onSelectPage={(wikiPage) => {
                // 列表只返回轻量列（正文/来源为空），详情按需取。
                // 先放列表项（标题等立即可见），正文异步补全。
                setSelectedPage(wikiPage);
                if (selectedKB && wikiPage) {
                  void getWikiPageDetail(selectedKB.id, wikiPage.id)
                    .then((full) => setSelectedPage((cur) => (cur?.id === full.id ? full : cur)))
                    .catch(() => { /* 详情失败保留列表项，标题仍可读 */ });
                }
              }}
            />
          )}

          {/* Search Tab */}
          {detailTab === 'search' && (
            <KnowledgeSearchTab
              kbId={selectedKB.id}
              query={searchQuery}
              results={searchResults}
              isPending={searchMutation.isPending}
              onQueryChange={setSearchQuery}
              onSearch={(query) => searchMutation.mutate(query)}
            />
          )}

          {/* Reviews Tab */}
          {detailTab === 'reviews' && <ReviewQueue kbId={selectedKB.id} />}

          {/* Graph Tab */}
          {detailTab === 'graph' && <KnowledgeGraph kbId={selectedKB.id} />}

          {/* ACL Tab */}
          {detailTab === 'acl' && (
            <KnowledgeACLTab
              kbId={selectedKB.id}
              canManage={canManageSelectedKB}
            />
          )}
        </div>
      )}

      <CreateKBDialog open={createOpen} onClose={() => setCreateOpen(false)} />

      <AlertDialog
        open={deletingKB !== null}
        onOpenChange={(next) => !next && setDeletingKB(null)}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>删除知识库</AlertDialogTitle>
            <AlertDialogDescription>
              确定删除知识库「{deletingKB?.name}」？所有文档和 Wiki 页面将一并删除。
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={deleteKBMutation.isPending}>取消</AlertDialogCancel>
            <AlertDialogAction
              className="bg-rose-600 text-white hover:bg-rose-600/90"
              disabled={deleteKBMutation.isPending}
              onClick={(event) => {
                event.preventDefault();
                if (deletingKB) deleteKBMutation.mutate(deletingKB.id);
              }}
            >
              {deleteKBMutation.isPending ? <Loader2 size={14} className="animate-spin" /> : null}
              确认删除
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <AlertDialog
        open={deletingDoc !== null}
        onOpenChange={(next) => !next && setDeletingDoc(null)}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>删除文档</AlertDialogTitle>
            <AlertDialogDescription>确定删除文档「{deletingDoc?.title}」？</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={deleteDocMutation.isPending}>取消</AlertDialogCancel>
            <AlertDialogAction
              className="bg-rose-600 text-white hover:bg-rose-600/90"
              disabled={deleteDocMutation.isPending}
              onClick={(event) => {
                event.preventDefault();
                if (deletingDoc && selectedKB) {
                  deleteDocMutation.mutate({ kbId: selectedKB.id, docId: deletingDoc.docId });
                }
              }}
            >
              {deleteDocMutation.isPending ? <Loader2 size={14} className="animate-spin" /> : null}
              确认删除
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
