/**
 * 智能体配置：TanStack Query 数据层 + TanStack Table
 * + react-hook-form/zod 表单 + shadcn Select/Dialog/AlertDialog/Tabs。
 * 后端 API 不变（services/agentProfileService.ts、userService.ts、integrationService.ts）。
 * 页面骨架与状态编排；编辑弹窗拆分至同目录子文件。
 */
import * as React from 'react';
import type { ColumnDef } from '@tanstack/react-table';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { Bot, Loader2, Pencil, Plus, RefreshCw, RotateCcw, Trash2 } from 'lucide-react';
import { DataTable } from './data-table';
import { EmptyState } from '@/components/ui/EmptyState';
import { AdminPageHeader, ErrorBanner, KpiPill } from './shared';
import { RowActions } from './RowActions';
import { Button } from '@/components/shadcn/button';
import { Skeleton } from '@/components/shadcn/skeleton';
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
import { formatApiDate } from '@/lib/datetime';
import { cn } from '@/lib/utils';
import {
  AgentProfile,
  deleteAgentProfile,
  getAgentProfiles,
  restoreAgentProfileDefaults,
} from '@/services/agentProfileService';
import { listUsers } from '@/services/userService';
import { AgentMode } from '@/services/toolConfigService';
import { listSystems } from '@/services/integrationService';
import { AgentFormDialog } from './AgentFormDialog';
import { modeLabel } from './agentHelpers';
import { toastError } from '../../lib/errors';
import { usePermission } from '../../hooks/usePermission';

// ---------------------------------------------------------------------------
// 主页面
// ---------------------------------------------------------------------------

export const AgentManagement = () => {
  const queryClient = useQueryClient();
  // 用户下拉仅用于「分配可见用户」，需要用户查询权限点 user:view。
  // 页面门槛 agent:manage 并不同时授予 user:view，无条件请求只会吃到 403。
  const { can: canPerm } = usePermission();
  const [formOpen, setFormOpen] = React.useState(false);
  const [editingProfile, setEditingProfile] = React.useState<AgentProfile | null>(null);
  const [deletingProfile, setDeletingProfile] = React.useState<AgentProfile | null>(null);
  const [restoringProfile, setRestoringProfile] = React.useState<AgentProfile | null>(null);

  const profilesQuery = useQuery({
    queryKey: ['admin', 'agents'],
    queryFn: getAgentProfiles,
  });

  const usersQuery = useQuery({
    queryKey: ['admin', 'users', 'all'],
    queryFn: () => listUsers({ offset: 0, limit: 100 }),
    select: (data) => data.items.filter((user) => user.is_active),
    // 没有 user:view 就不发请求：避免运营角色进入本页时静默 403
    enabled: canPerm('user:view'),
  });

  const systemsQuery = useQuery({
    queryKey: ['admin', 'integrations', 'enabled'],
    queryFn: async () => {
      const response = await listSystems();
      return response.items.filter((s) => s.enabled);
    },
    retry: 0,
  });

  const profiles = profilesQuery.data?.items ?? [];
  const catalog = profilesQuery.data?.catalog ?? [];
  const availableSkills = profilesQuery.data?.available_skills ?? [];
  const availableUsers = usersQuery.data ?? [];
  const externalSystems = systemsQuery.data ?? [];

  const deleteMutation = useMutation({
    mutationFn: (profileId: number) => deleteAgentProfile(profileId),
    onSuccess: () => {
      toast.success('智能体已删除');
      setDeletingProfile(null);
      void queryClient.invalidateQueries({ queryKey: ['admin', 'agents'] });
    },
    onError: (err: Error) => toast.error(toastError(err, '删除失败')),
  });

  const restoreMutation = useMutation({
    mutationFn: (profileId: number) => restoreAgentProfileDefaults(profileId),
    onSuccess: () => {
      toast.success('已还原为出厂默认');
      setRestoringProfile(null);
      void queryClient.invalidateQueries({ queryKey: ['admin', 'agents'] });
    },
    onError: (err: Error) => toast.error(toastError(err, '还原失败')),
  });

  const enabledAgents = profiles.filter((profile) => profile.enabled).length;
  const listedAgents = profiles.filter((profile) => profile.listed).length;
  const totalBindings = profiles.reduce((sum, profile) => sum + profile.skills.length, 0);

  const columns = React.useMemo<ColumnDef<AgentProfile, unknown>[]>(
    () => [
      {
        id: 'agent',
        header: '智能体',
        cell: ({ row }) => {
          const profile = row.original;
          return (
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <p className="truncate text-sm font-semibold text-[var(--foreground)]">{profile.name}</p>
                {profile.is_builtin && (
                  <span className="rounded-full border border-[var(--border-subtle)] bg-[var(--surface-2)] px-2 py-0.5 text-[10px] font-semibold text-[var(--foreground)]">
                    内置
                  </span>
                )}
              </div>
              <p className="mt-0.5 truncate text-xs font-semibold tracking-wide text-[var(--muted-foreground)]">
                {profile.slug}
              </p>
              <p className="mt-1 line-clamp-2 max-w-[360px] text-sm font-medium leading-6 text-[var(--muted-foreground)]">
                {profile.description || '暂无描述'}
              </p>
              {/* 创建人：用户自建的智能体必须能追溯出处，否则混在列表里
                  完全看不出是谁建的（这也是"控制用户自建智能体"的前提）。 */}
              <p className="mt-1 truncate text-xs text-[var(--muted-foreground)]">
                {profile.is_builtin
                  ? '平台内置'
                  : profile.owner_name
                    ? `创建人：${profile.owner_name}${profile.owner_email ? `（${profile.owner_email}）` : ''}`
                    : profile.owner_id
                      ? `创建人 ID：${profile.owner_id}`
                      : '创建人未知'}
              </p>
            </div>
          );
        },
      },
      {
        accessorKey: 'response_mode',
        header: '模式',
        cell: ({ getValue }) => (
          <span className="text-sm font-semibold text-[var(--foreground)]">
            {modeLabel(getValue() as AgentMode)}
          </span>
        ),
      },
      {
        id: 'tools',
        header: '工具',
        enableSorting: false,
        cell: ({ row }) => {
          const profile = row.original;
          return (
            <span className="text-sm font-medium text-[var(--muted-foreground)]">
              {profile.tools.filter((tool) => tool.enabled).length} / {profile.tools.length}
            </span>
          );
        },
      },
      {
        id: 'skills',
        header: 'Skill',
        enableSorting: false,
        cell: ({ row }) => {
          const profile = row.original;
          if (profile.skills.length === 0) {
            return <span className="text-sm font-medium text-[var(--muted-foreground)]">未绑定</span>;
          }
          return (
            <div className="flex flex-wrap gap-1.5">
              {profile.skills.slice(0, 2).map((skill) => (
                <span
                  key={skill.id}
                  className="rounded-full border border-[var(--border-subtle)] bg-[var(--surface-1)] px-2.5 py-0.5 text-[11px] font-medium text-[var(--muted-foreground)]"
                >
                  {skill.name}
                </span>
              ))}
              {profile.skills.length > 2 && (
                <span className="rounded-full border border-[var(--border-subtle)] bg-[var(--surface-1)] px-2.5 py-0.5 text-[11px] font-medium text-[var(--muted-foreground)]">
                  +{profile.skills.length - 2}
                </span>
              )}
            </div>
          );
        },
      },
      {
        id: 'status',
        header: '状态',
        enableSorting: false,
        cell: ({ row }) => {
          const profile = row.original;
          return (
            <div className="flex flex-wrap gap-1.5">
              <span
                className={cn(
                  'inline-flex items-center rounded-full border px-2.5 py-0.5 text-[11px] font-semibold',
                  profile.enabled
                    ? 'border-emerald-200/80 bg-emerald-50 text-emerald-700'
                    : 'border-[var(--border-subtle)] bg-[var(--surface-2)] text-[var(--muted-foreground)]',
                )}
              >
                {profile.enabled ? '启用' : '停用'}
              </span>
              <span
                className={cn(
                  'inline-flex items-center rounded-full border px-2.5 py-0.5 text-[11px] font-semibold',
                  profile.listed
                    ? 'border-amber-200/80 bg-amber-50 text-amber-700'
                    : 'border-[var(--border-subtle)] bg-[var(--surface-2)] text-[var(--muted-foreground)]',
                )}
              >
                {profile.listed ? '上架' : '未上架'}
              </span>
              <span className="inline-flex items-center rounded-full border border-[var(--border-subtle)] bg-[var(--surface-2)] px-2.5 py-0.5 text-[11px] font-semibold text-[var(--foreground)]">
                {profile.audience_mode === 'selected'
                  ? `指定用户 ${profile.audience_users.length}`
                  : '全体用户'}
              </span>
            </div>
          );
        },
      },
      {
        accessorKey: 'updated_at',
        header: '更新时间',
        cell: ({ getValue }) => (
          <span className="text-sm font-medium text-[var(--muted-foreground)]">{formatApiDate(String(getValue()))}</span>
        ),
      },
      {
        id: 'actions',
        header: () => <span className="block">操作</span>,
        enableSorting: false,
        meta: { align: 'right' },
        cell: ({ row }) => {
          const profile = row.original;
          return (
            <RowActions
              actions={[
                {
                  label: '编辑',
                  icon: <Pencil size={15} />,
                  // 必须同时打开弹窗：只设 editingProfile 而 formOpen 仍为 false，
                  // Dialog 的 open 恒为假 —— 点「编辑」看起来毫无反应。
                  onClick: () => {
                    setEditingProfile(profile);
                    setFormOpen(true);
                  },
                },
                // 内置智能体只能被管理员改写，且永不提供「删除」——删掉会
                // 连累所有已安装的用户。改坏了用「还原默认」回到出厂定义。
                ...(profile.is_builtin
                  ? [
                      {
                        label: '还原默认',
                        icon: <RotateCcw size={15} />,
                        onClick: () => setRestoringProfile(profile),
                      },
                    ]
                  : [
                      {
                        label: '删除',
                        icon: <Trash2 size={15} />,
                        tone: 'danger' as const,
                        onClick: () => setDeletingProfile(profile),
                      },
                    ]),
              ]}
            />
          );
        },
      },
    ],
    [],
  );

  if (profilesQuery.isLoading) {
    return (
      <div className="space-y-3">
        <AdminPageHeader kicker="智能体配置" title="智能体目录" />
        <div className="space-y-3 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-1)] p-5 shadow-sm">
          {Array.from({ length: 5 }).map((_, index) => (
            <div key={index} className="space-y-2 rounded-lg border border-[var(--border-subtle)] p-4">
              <Skeleton className="h-4 w-1/4" />
              <Skeleton className="h-3 w-1/3" />
              <Skeleton className="h-3 w-2/3" />
            </div>
          ))}
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-3">
      <AdminPageHeader
        kicker="智能体配置"
        title="智能体目录"
        actions={
          <>
            <KpiPill label="共" value={profiles.length} />
            <KpiPill label="已启用" value={enabledAgents} />
            <KpiPill label="已上架" value={listedAgents} />
            <KpiPill label="绑定" value={totalBindings} />
            <Button
              variant="outline"
              size="sm"
              className="gap-1.5"
              onClick={() => void profilesQuery.refetch()}
              disabled={profilesQuery.isFetching}
            >
              {profilesQuery.isFetching ? (
                <Loader2 size={14} className="animate-spin" />
              ) : (
                <RefreshCw size={14} />
              )}
              刷新
            </Button>
            <Button
              size="sm"
              className="gap-1.5"
              onClick={() => {
                setEditingProfile(null);
                setFormOpen(true);
              }}
            >
              <Plus size={14} />
              新建
            </Button>
          </>
        }
      />

      {profilesQuery.isError ? (
        <ErrorBanner message={toastError(profilesQuery.error, '智能体配置加载失败')} onRetry={() => void profilesQuery.refetch()} />
      ) : null}

      {/* 辅助数据失败不阻塞主表格，但需要明确提示，避免把"加载失败"误读成"没有数据" */}
      {usersQuery.isError || systemsQuery.isError ? (
        <div className="rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm font-medium text-amber-800 dark:border-amber-500/40 dark:bg-amber-500/10 dark:text-amber-300">
          {usersQuery.isError ? '用户列表加载失败，编辑弹窗中的「指定用户」范围暂不可用。' : ''}
          {usersQuery.isError && systemsQuery.isError ? ' ' : ''}
          {systemsQuery.isError ? '集成列表加载失败，编辑弹窗中的「集成」面板暂不可用。' : ''}
        </div>
      ) : null}

      <section className="admin-surface-card">
        <DataTable
          columns={columns}
          data={profiles}
          pageSize={10}
          emptyState={
            <EmptyState
              size="compact"
              icon={<Bot className="size-4" />}
              title="还没有智能体配置"
              description="先创建一个智能体，再为它绑定工具和 Skill。"
            />
          }
        />
      </section>

      <AgentFormDialog
        open={formOpen}
        editingProfile={editingProfile}
        catalog={catalog}
        availableSkills={availableSkills}
        availableUsers={availableUsers}
        externalSystems={externalSystems}
        onClose={() => {
          setFormOpen(false);
          setEditingProfile(null);
        }}
      />

      {/* 还原默认：内置智能体被管理员改坏后的退路，不可撤销但可再改 */}
      <AlertDialog
        open={restoringProfile !== null}
        onOpenChange={(next) => !next && setRestoringProfile(null)}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>还原为出厂默认</AlertDialogTitle>
            <AlertDialogDescription>
              将把「{restoringProfile?.name}」的名称、系统提示词、响应模式、
              工具开关与审批、绑定技能全部恢复成平台内置定义，当前的自定义改动会丢失。
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={restoreMutation.isPending}>取消</AlertDialogCancel>
            <AlertDialogAction
              onClick={() => restoringProfile && restoreMutation.mutate(restoringProfile.id)}
              disabled={restoreMutation.isPending}
            >
              {restoreMutation.isPending && <Loader2 size={14} className="animate-spin" />}
              确认还原
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <AlertDialog
        open={deletingProfile !== null}
        onOpenChange={(next) => !next && setDeletingProfile(null)}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>删除智能体</AlertDialogTitle>
            <AlertDialogDescription>
              确认删除智能体「{deletingProfile?.name}」吗？删除后用户将无法继续使用该智能体。
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={deleteMutation.isPending}>取消</AlertDialogCancel>
            <AlertDialogAction
              className="bg-rose-600 text-white hover:bg-rose-600/90"
              disabled={deleteMutation.isPending}
              onClick={(event) => {
                event.preventDefault();
                if (deletingProfile) deleteMutation.mutate(deletingProfile.id);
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
