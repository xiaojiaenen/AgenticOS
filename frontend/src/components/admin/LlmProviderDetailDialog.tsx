/**
 * 提供商详情弹窗：模型目录 / 用途绑定 / 账号池三合一。
 *
 * 之前这里只有「模型 / 账号」两个标签，模型面板把「目录 + 用途绑定」纵向堆在
 * 一起，配一个模型要来回滚，用户反馈"看着不是主流的样子，配置各种模型也不
 * 方便"。现在拆成三个清晰标签：
 *
 *   1. 模型     —— 已配置模型清单、从 API 发现（勾选批量加入）、手动添加；
 *   2. 用途绑定 —— 每个用途一张卡，一眼看清绑定了谁，下拉即切（自动保存）；
 *   3. 账号池   —— 保留原有 LlmProviderCredentialPanel，不做功能删减。
 *
 * 弹窗固定高度、内容区独立滚动、标题栏常驻；用途状态提升到弹窗 body，
 * 三个标签间共享，不会切一次标签就丢掉未保存的上下文。
 */
import { useEffect, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import {
  AlertTriangle,
  Check,
  ChevronDown,
  ImageIcon,
  Layers3,
  Loader2,
  MessageSquareText,
  Plus,
  RefreshCw,
  Sparkles,
  Trash2,
  Zap,
} from 'lucide-react';
import { Button } from '@/components/shadcn/button';
import { Checkbox } from '@/components/shadcn/checkbox';
import { Combobox } from '@/components/shadcn/combobox';
import { Input } from '@/components/shadcn/input';
import { Label } from '@/components/shadcn/label';
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from '@/components/shadcn/popover';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/shadcn/tabs';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/shadcn/dialog';
import { StatusPill } from './shared';
import { LlmProviderCredentialPanel } from './LlmProviderCredentialPanel';
import { apiFetch } from '@/services/apiClient';
import {
  deleteProviderModel,
  discoverProviderModels,
  listProviderModels,
  updateProviderRoles,
  type DiscoveredModel,
  type DiscoveryResult,
  type LlmProvider,
  type RoleOption,
} from '@/services/llmProviderService';
import { toastError } from '../../lib/errors';

export type ProviderDetailTab = 'models' | 'roles' | 'accounts';

const STATUS_TONE = {
  active: 'active',
  pending: 'inactive',
  expired: 'warning',
  failed: 'warning',
  disabled: 'inactive',
} as const;

const STATUS_LABEL: Record<string, string> = {
  active: '可用',
  pending: '未登录',
  expired: '已失效',
  failed: '登录失败',
  disabled: '已停用',
};

const TASK_LABELS: Record<string, string> = {
  'text-generation': '文本生成',
  'image-text-to-text': '图像理解',
  'text-to-image': '文生图',
  'text-embedding': '文本向量',
  embedding: '文本向量',
  'any-to-any': '多模态',
};

/** 角色图标：后端 role_options 是权威来源，这里只负责视觉速记。 */
const ROLE_ICONS: Record<string, typeof MessageSquareText> = {
  chat: MessageSquareText,
  fast: Zap,
  image: ImageIcon,
  embedding: Layers3,
};

/** 老响应没有 follows_main 字段时按此兜底，避免文案误导。 */
const NON_FOLLOWING_ROLES = new Set(['image', 'embedding']);
const EMPTY_VALUE = '__unset__';

/** 引用稳定的空数组：直接写 ?? [] 会让 useMemo 的依赖每次渲染都变 */
const NO_MODELS: DiscoveredModel[] = [];

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '');
const PROVIDERS_ENDPOINT = `${API_BASE_URL}/api/v1/settings/llm-providers`;

/** 手动添加模型：后端已有该端点，但 service 层尚未导出，就地封装避免改动公共 API。 */
async function createModel(
  providerId: number,
  input: { model_name: string; task_type: string },
): Promise<{ model_name: string; task_type: string }> {
  return apiFetch<{ model_name: string; task_type: string }>(
    `${PROVIDERS_ENDPOINT}/${providerId}/models`,
    { method: 'POST', body: JSON.stringify(input) },
    '添加模型失败',
  );
}

function roleUnsetLabel(role: RoleOption): string {
  const followsMain = role.follows_main ?? !NON_FOLLOWING_ROLES.has(role.value);
  return followsMain ? '跟随主模型' : '未绑定（回退环境变量配置）';
}

/** 模型行内「设为用途」菜单。受控 open，避免 Popover 在列表里错位。 */
function RoleAssignMenu({
  modelName,
  roles,
  roleOptions,
  disabled,
  onAssign,
}: {
  modelName: string;
  roles: Record<string, string>;
  roleOptions: RoleOption[];
  disabled: boolean;
  onAssign: (role: string) => void;
}) {
  const [open, setOpen] = useState(false);
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button size="sm" variant="ghost" className="h-7 px-2 text-[11px]" disabled={disabled}>
          设为用途
          <ChevronDown className="ml-1 h-3 w-3 opacity-60" />
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" sideOffset={4} className="w-64 p-1.5">
        <p className="px-2 py-1.5 text-[11px] font-medium text-[var(--muted-foreground)]">
          将「{modelName}」用于：
        </p>
        <div className="max-h-64 overflow-y-auto">
          {roleOptions.length === 0 ? (
            <p className="px-2 py-2 text-xs text-[var(--muted-foreground)]">暂无可绑定用途</p>
          ) : (
            roleOptions.map((role) => {
              const bound = roles[role.value] === modelName;
              return (
                <button
                  key={role.value}
                  type="button"
                  disabled={bound}
                  onClick={() => {
                    onAssign(role.value);
                    setOpen(false);
                  }}
                  className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-xs font-medium text-[var(--foreground)] hover:bg-[var(--surface-2)] disabled:opacity-50"
                >
                  <Check className={`h-3.5 w-3.5 ${bound ? 'opacity-100' : 'opacity-0'}`} />
                  <span className="min-w-0 flex-1 truncate">{role.label}</span>
                  {bound ? <span className="text-[10px] text-[var(--muted-foreground)]">已绑定</span> : null}
                </button>
              );
            })
          )}
        </div>
      </PopoverContent>
    </Popover>
  );
}

function ProviderDetailBody({
  provider,
  tab,
  onTabChange,
}: {
  provider: LlmProvider;
  tab: ProviderDetailTab;
  onTabChange: (tab: ProviderDetailTab) => void;
}) {
  const queryClient = useQueryClient();
  const [roles, setRoles] = useState<Record<string, string>>({});

  // 发现 / 手动添加面板
  const [discoveryOpen, setDiscoveryOpen] = useState(false);
  const [discovered, setDiscovered] = useState<DiscoveryResult['models']>([]);
  const [selectedNames, setSelectedNames] = useState<Set<string>>(new Set());
  const [manualOpen, setManualOpen] = useState(false);
  const [manualName, setManualName] = useState('');
  const [manualTaskType, setManualTaskType] = useState('text-generation');

  const modelsQuery = useQuery({
    queryKey: ['admin', 'llm-provider-models', provider.id],
    queryFn: () => listProviderModels(provider.id),
  });

  const models = modelsQuery.data?.items ?? NO_MODELS;
  const roleOptions = modelsQuery.data?.role_options ?? [];

  /** 目录里模型名去重：同一个 name 可能有 base / thinking 两个入口 */
  const modelNames = useMemo(
    () => Array.from(new Set(models.map((item) => item.model_name))).sort(),
    [models],
  );

  useEffect(() => {
    if (modelsQuery.data) setRoles(modelsQuery.data.roles ?? {});
  }, [modelsQuery.data]);

  const roleLabel = (value: string) =>
    roleOptions.find((option) => option.value === value)?.label ?? value;

  const invalidate = () => {
    void queryClient.invalidateQueries({
      queryKey: ['admin', 'llm-provider-models', provider.id],
    });
    void queryClient.invalidateQueries({ queryKey: ['admin', 'llm-providers'] });
  };

  /** 用途变更即时落库（用途绑定 tab 的下拉与模型行的「设为用途」共用）。 */
  const bindRoleMutation = useMutation({
    mutationFn: (next: Record<string, string>) => updateProviderRoles(provider.id, next),
    onMutate: (next) => {
      const previous = roles;
      setRoles(next);
      return { previous };
    },
    onSuccess: (result) => {
      setRoles(result.roles ?? {});
      toast.success('用途绑定已保存');
      invalidate();
    },
    onError: (err: Error, _next, context) => {
      setRoles(context?.previous ?? roles);
      toast.error(toastError(err, '保存用途绑定失败'));
    },
  });

  const setRoleBinding = (role: string, modelName: string | null) => {
    const next = { ...roles };
    if (modelName) next[role] = modelName;
    else delete next[role];
    bindRoleMutation.mutate(next);
  };

  const deleteMutation = useMutation({
    mutationFn: (modelId: number) => deleteProviderModel(provider.id, modelId),
    onSuccess: () => {
      toast.success('已从目录移除');
      invalidate();
    },
    onError: (err: Error) => toast.error(toastError(err, '删除失败')),
  });

  /**
   * 发现模型：persist=false 只预演，不写库。用户勾选后再批量加入，
   * 避免"一点发现就把上游几百个模型全塞进目录"。
   */
  const discoverMutation = useMutation({
    mutationFn: () => discoverProviderModels(provider.id, false),
    onSuccess: (result) => {
      if (!result.ok) {
        toast.error(result.meta?.message || '没有发现可用模型');
        return;
      }
      setDiscovered(result.models);
      setDiscoveryOpen(true);
      // 默认勾选目录里还没有的模型，已存在的保持不动
      setSelectedNames(new Set(result.models.map((m) => m.model_name)));
      toast.success(`发现 ${result.models.length} 个模型，勾选后可批量加入`);
    },
    onError: (err: Error) => toast.error(toastError(err, '发现模型失败')),
  });

  /** 批量加入：逐个调后端已有的 create 端点（幂等 upsert）。 */
  const batchAddMutation = useMutation({
    mutationFn: async (names: string[]) => {
      const taskTypes = new Map(discovered.map((m) => [m.model_name, m.task_type]));
      let added = 0;
      for (const name of names) {
        await createModel(provider.id, {
          model_name: name,
          task_type: taskTypes.get(name) || 'text-generation',
        });
        added += 1;
      }
      return added;
    },
    onSuccess: (count) => {
      toast.success(`已加入 ${count} 个模型`);
      setDiscoveryOpen(false);
      setDiscovered([]);
      setSelectedNames(new Set());
      invalidate();
    },
    onError: (err: Error) => toast.error(toastError(err, '批量添加失败')),
    onSettled: () => invalidate(),
  });

  /** 完全对齐上游（保留原有能力）：会移除上游已下架的模型与失效绑定。 */
  const syncMutation = useMutation({
    mutationFn: () => discoverProviderModels(provider.id, true),
    onSuccess: (result) => {
      if (!result.ok) {
        toast.error(result.meta?.message || '同步失败');
        return;
      }
      const parts = [`新增 ${result.added}`, `更新 ${result.updated}`];
      if (result.removed > 0) parts.push(`移除 ${result.removed}`);
      toast.success(`已同步 ${result.models.length} 个模型（${parts.join(' / ')}）`);
      if (result.cleared_roles?.length) {
        toast.warning(
          `模型已下架，以下用途绑定被重置为「跟随主模型」：${result.cleared_roles.join('、')}`,
          { duration: 8000 },
        );
      }
      if (result.primary_replaced) {
        toast.warning(
          `主模型「${result.primary_replaced}」已下架，已自动切换到当前目录中的第一个文本模型。请到「基本信息」确认是否符合预期。`,
          { duration: 10000 },
        );
      }
      setDiscoveryOpen(false);
      invalidate();
    },
    onError: (err: Error) => toast.error(toastError(err, '同步失败')),
  });

  const manualMutation = useMutation({
    mutationFn: () =>
      createModel(provider.id, {
        model_name: manualName.trim(),
        task_type: manualTaskType.trim() || 'text-generation',
      }),
    onSuccess: () => {
      toast.success('模型已加入目录');
      setManualName('');
      setManualTaskType('text-generation');
      setManualOpen(false);
      invalidate();
    },
    onError: (err: Error) => toast.error(toastError(err, '添加模型失败')),
  });

  const selectedList = Array.from(selectedNames);
  const busy =
    bindRoleMutation.isPending ||
    deleteMutation.isPending ||
    discoverMutation.isPending ||
    batchAddMutation.isPending ||
    syncMutation.isPending ||
    manualMutation.isPending;

  return (
    <Tabs
      value={tab}
      onValueChange={(value) => onTabChange(value as ProviderDetailTab)}
      className="flex min-h-0 flex-1 flex-col gap-0"
    >
      {/* 标题栏常驻：切标签、滚动内容都不丢上下文 */}
      <DialogHeader className="shrink-0 gap-1 border-b border-[var(--border-subtle)] px-5 py-4">
        <DialogTitle className="flex flex-wrap items-center gap-2 pr-8">
          <span className="text-base font-semibold text-[var(--foreground)]">
            {provider.name}
          </span>
          {provider.is_active ? <StatusPill tone="active">生效中</StatusPill> : null}
          {!provider.enabled ? <StatusPill tone="inactive">已停用</StatusPill> : null}
          <StatusPill tone="info">{provider.provider_type_label}</StatusPill>
          {provider.needs_cookie ? (
            <StatusPill
              tone={
                STATUS_TONE[(provider.credential?.status ?? 'pending') as keyof typeof STATUS_TONE] ??
                'inactive'
              }
            >
              登录态：{STATUS_LABEL[provider.credential?.status ?? 'pending'] ?? '未登录'}
            </StatusPill>
          ) : null}
        </DialogTitle>
        <DialogDescription className="truncate font-mono text-[11px]">
          {provider.base_url}
          {provider.model ? ` · ${provider.model}` : ''}
          <span className="ml-2 opacity-70">{provider.slug}</span>
        </DialogDescription>

        <TabsList
          variant="line"
          className="mt-3 h-9 w-full justify-start gap-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-2)] p-1"
        >
          <TabsTrigger
            value="models"
            className="h-7 rounded-md px-3 text-xs font-semibold data-[state=active]:bg-[var(--surface-1)] data-[state=active]:text-[var(--foreground)] data-[state=active]:shadow-sm"
          >
            模型
            <span className="ml-1 rounded-full bg-[var(--surface-3)] px-1.5 text-[10px] tabular-nums text-[var(--muted-foreground)]">
              {models.length}
            </span>
          </TabsTrigger>
          <TabsTrigger
            value="roles"
            className="h-7 rounded-md px-3 text-xs font-semibold data-[state=active]:bg-[var(--surface-1)] data-[state=active]:text-[var(--foreground)] data-[state=active]:shadow-sm"
          >
            用途绑定
          </TabsTrigger>
          {provider.needs_cookie ? (
            <TabsTrigger
              value="accounts"
              className="h-7 rounded-md px-3 text-xs font-semibold data-[state=active]:bg-[var(--surface-1)] data-[state=active]:text-[var(--foreground)] data-[state=active]:shadow-sm"
            >
              账号池
              {provider.account_count ? (
                <span className="ml-1 rounded-full bg-[var(--surface-3)] px-1.5 text-[10px] tabular-nums text-[var(--muted-foreground)]">
                  {provider.account_count}
                </span>
              ) : null}
            </TabsTrigger>
          ) : null}
        </TabsList>
      </DialogHeader>

      {/* 内容区独立滚动：长列表不再把页面拉长 */}
      <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
        {/* ------------------------------ 模型 tab ------------------------------ */}
        <TabsContent value="models" className="m-0 space-y-3">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm font-semibold text-[var(--foreground)]">已配置模型</span>
            {modelsQuery.isLoading ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin text-[var(--muted-foreground)]" />
            ) : (
              <StatusPill tone={models.length > 0 ? 'info' : 'inactive'}>
                {models.length} 个模型
              </StatusPill>
            )}
            <div className="ml-auto flex flex-wrap items-center gap-1.5">
              <Button
                size="sm"
                onClick={() => discoverMutation.mutate()}
                disabled={busy}
                title="从上游拉取模型清单（预演，不写库），勾选后再批量加入"
              >
                {discoverMutation.isPending ? (
                  <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Sparkles className="mr-1.5 h-3.5 w-3.5" />
                )}
                从 API 发现模型
              </Button>
              <Button
                size="sm"
                variant="outline"
                onClick={() => setManualOpen((open) => !open)}
                disabled={busy}
              >
                <Plus className="mr-1.5 h-3.5 w-3.5" />
                手动添加模型
              </Button>
              <Button
                size="sm"
                variant="ghost"
                onClick={() => syncMutation.mutate()}
                disabled={busy}
                title="完全对齐上游：新增/更新模型，并移除上游已下架的模型及失效绑定"
              >
                {syncMutation.isPending ? (
                  <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
                ) : (
                  <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
                )}
                完全同步
              </Button>
            </div>
          </div>

          {/* 发现结果：勾选批量加入 */}
          {discoveryOpen ? (
            <div className="space-y-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-2)] p-3.5">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-xs font-semibold text-[var(--foreground)]">
                  发现结果 · {discovered.length} 个
                </span>
                <span className="text-[11px] font-medium text-[var(--muted-foreground)]">
                  勾选要加入目录的模型
                </span>
                <div className="ml-auto flex items-center gap-1.5">
                  <Button
                    size="sm"
                    variant="ghost"
                    className="h-7 px-2 text-[11px]"
                    onClick={() =>
                      setSelectedNames(
                        selectedList.length === discovered.length
                          ? new Set()
                          : new Set(discovered.map((m) => m.model_name)),
                      )
                    }
                  >
                    {selectedList.length === discovered.length ? '取消全选' : '全选'}
                  </Button>
                  <Button
                    size="sm"
                    disabled={selectedList.length === 0 || busy}
                    onClick={() => batchAddMutation.mutate(selectedList)}
                  >
                    {batchAddMutation.isPending ? (
                      <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Plus className="mr-1.5 h-3.5 w-3.5" />
                    )}
                    加入所选 ({selectedList.length})
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    className="h-7 px-2"
                    onClick={() => {
                      setDiscoveryOpen(false);
                      setDiscovered([]);
                      setSelectedNames(new Set());
                    }}
                  >
                    关闭
                  </Button>
                </div>
              </div>
              <div className="max-h-56 space-y-1 overflow-y-auto rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-1)] p-1.5">
                {discovered.length === 0 ? (
                  <p className="px-2 py-3 text-xs text-[var(--muted-foreground)]">
                    上游没有返回模型
                  </p>
                ) : (
                  discovered.map((item) => {
                    const checked = selectedNames.has(item.model_name);
                    return (
                      <label
                        key={item.model_key || item.model_name}
                        className="flex cursor-pointer items-center gap-2.5 rounded-md px-2 py-1.5 hover:bg-[var(--surface-2)]"
                      >
                        <Checkbox
                          checked={checked}
                          onCheckedChange={(value) =>
                            setSelectedNames((prev) => {
                              const next = new Set(prev);
                              if (value === true) next.add(item.model_name);
                              else next.delete(item.model_name);
                              return next;
                            })
                          }
                          aria-label={`选择模型 ${item.model_name}`}
                        />
                        <span className="min-w-0 flex-1 truncate font-mono text-xs font-semibold text-[var(--foreground)]">
                          {item.model_name}
                        </span>
                        <span className="shrink-0 text-[11px] font-medium text-[var(--muted-foreground)]">
                          {TASK_LABELS[item.task_type] ?? item.task_type}
                        </span>
                      </label>
                    );
                  })
                )}
              </div>
            </div>
          ) : null}

          {/* 手动添加 */}
          {manualOpen ? (
            <div className="space-y-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-2)] p-3.5">
              <div className="flex flex-wrap items-end gap-2">
                <div className="grid min-w-64 flex-1 gap-1.5">
                  <Label htmlFor="manual-model-name">请求体里的模型名</Label>
                  <Input
                    id="manual-model-name"
                    value={manualName}
                    onChange={(event) => setManualName(event.target.value)}
                    placeholder="例如 Qwen3.6-35B-A3B"
                    className="font-mono"
                  />
                </div>
                <div className="grid w-44 gap-1.5">
                  <Label htmlFor="manual-model-type">类型</Label>
                  <Input
                    id="manual-model-type"
                    value={manualTaskType}
                    onChange={(event) => setManualTaskType(event.target.value)}
                    placeholder="text-generation"
                  />
                </div>
                <Button
                  size="sm"
                  onClick={() => manualMutation.mutate()}
                  disabled={busy || !manualName.trim()}
                >
                  {manualMutation.isPending ? (
                    <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Plus className="mr-1.5 h-3.5 w-3.5" />
                  )}
                  加入目录
                </Button>
              </div>
              <p className="text-[11px] leading-relaxed text-[var(--muted-foreground)]">
                上游不暴露 /models 时用它登记模型名。下次「完全同步」若上游没有该模型会被移除。
              </p>
            </div>
          ) : null}

          {/* 模型清单 */}
          {models.length === 0 && !modelsQuery.isLoading ? (
            <p className="rounded-lg border border-dashed border-[var(--border-subtle)] px-3.5 py-6 text-center text-xs font-medium text-[var(--muted-foreground)]">
              还没有模型。点「从 API 发现模型」拉取清单，或「手动添加模型」直接登记。
            </p>
          ) : (
            <div className="overflow-hidden rounded-xl border border-[var(--border-subtle)]">
              <div className="grid grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)_auto] items-center gap-3 border-b border-[var(--border-subtle)] bg-[var(--surface-2)] px-3.5 py-2 text-[11px] font-semibold text-[var(--muted-foreground)]">
                <span>模型名</span>
                <span>用途标签 / 类型</span>
                <span className="text-right">操作</span>
              </div>
              <div className="divide-y divide-[var(--border-subtle)]">
                {models.map((item) => {
                  const boundRoles = Object.entries(roles)
                    .filter(([, value]) => value === item.model_name)
                    .map(([role]) => role);
                  const isPrimary = provider.model === item.model_name;
                  return (
                    <div
                      key={item.id}
                      className="grid grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)_auto] items-center gap-3 px-3.5 py-2.5 transition-colors hover:bg-[var(--surface-2)]/60"
                    >
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="truncate font-mono text-xs font-semibold text-[var(--foreground)]">
                            {item.model_name}
                          </span>
                          {isPrimary ? <StatusPill tone="active">主模型</StatusPill> : null}
                        </div>
                        {item.model_key !== item.model_name ? (
                          <span className="mt-0.5 block truncate font-mono text-[10px] text-[var(--muted-foreground)]">
                            上游 ID：{item.model_key}
                          </span>
                        ) : null}
                      </div>
                      <div className="flex min-w-0 flex-wrap items-center gap-1">
                        {boundRoles.map((role) => (
                          <StatusPill key={role} tone="info">
                            {roleLabel(role)}
                          </StatusPill>
                        ))}
                        <span className="text-[11px] font-medium text-[var(--muted-foreground)]">
                          {TASK_LABELS[item.task_type] ?? item.task_type ?? '—'}
                          {item.max_tokens
                            ? ` · ${Math.round(item.max_tokens / 1024)}K`
                            : ''}
                        </span>
                      </div>
                      <div className="flex items-center justify-end gap-0.5">
                        <RoleAssignMenu
                          modelName={item.model_name}
                          roles={roles}
                          roleOptions={roleOptions}
                          disabled={busy}
                          onAssign={(role) => setRoleBinding(role, item.model_name)}
                        />
                        <Button
                          size="icon-sm"
                          variant="ghost"
                          className="text-red-600 hover:text-red-700 dark:text-red-400"
                          disabled={busy}
                          onClick={() => deleteMutation.mutate(item.id)}
                          title="从目录移除"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </Button>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}
        </TabsContent>

        {/* ---------------------------- 用途绑定 tab ---------------------------- */}
        <TabsContent value="roles" className="m-0 space-y-3">
          <div className="flex flex-wrap items-center gap-2">
            <div>
              <p className="text-sm font-semibold text-[var(--foreground)]">用途绑定</p>
              <p className="text-xs font-medium text-[var(--muted-foreground)]">
                下拉切换即保存。留空对 chat/fast 表示跟随主模型；image / embedding 走独立端点，留空会回退环境变量配置。
              </p>
            </div>
            {bindRoleMutation.isPending ? (
              <span className="ml-auto inline-flex items-center gap-1.5 text-[11px] font-medium text-[var(--muted-foreground)]">
                <Loader2 className="h-3 w-3 animate-spin" />
                保存中…
              </span>
            ) : null}
          </div>

          {roleOptions.length === 0 ? (
            <p className="flex items-start gap-1.5 rounded-lg border border-dashed border-[var(--border-subtle)] px-3.5 py-4 text-xs font-medium text-[var(--muted-foreground)]">
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <span>加载用途配置中，或该提供商暂未返回用途定义。</span>
            </p>
          ) : modelNames.length === 0 ? (
            <p className="flex items-start gap-1.5 rounded-lg border border-amber-200/70 bg-amber-50 px-3.5 py-3 text-xs font-medium text-amber-800 dark:border-amber-500/40 dark:bg-amber-500/10 dark:text-amber-300">
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <span>
                目录里还没有模型，下拉暂时选不到名字。先到「模型」标签发现或手动添加模型；
                embedding / image 也可以直接在下拉里输入名称。
              </span>
            </p>
          ) : null}

          <div className="grid gap-3 sm:grid-cols-2">
            {roleOptions.map((role) => {
              const Icon = ROLE_ICONS[role.value] ?? Sparkles;
              const followsMain = role.follows_main ?? !NON_FOLLOWING_ROLES.has(role.value);
              const unsetLabel = roleUnsetLabel(role);
              const current = roles[role.value];
              return (
                <div
                  key={role.value}
                  className="space-y-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-1)] p-3.5"
                >
                  <div className="flex items-start gap-2.5">
                    <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-2)] text-[var(--foreground)]">
                      <Icon className="h-4 w-4" />
                    </span>
                    <div className="min-w-0 flex-1">
                      <p className="text-xs font-semibold text-[var(--foreground)]">{role.label}</p>
                      <p className="mt-0.5 font-mono text-[10px] text-[var(--muted-foreground)]">
                        {role.value}
                      </p>
                    </div>
                    <StatusPill tone={current ? 'active' : 'inactive'}>
                      {current ? '已绑定' : '未绑定'}
                    </StatusPill>
                  </div>

                  <div className="grid gap-1.5">
                    <Combobox
                      aria-label={`${role.label}使用的模型`}
                      options={[
                        { value: EMPTY_VALUE, label: unsetLabel },
                        ...modelNames.map((name) => {
                          const match = models.find((item) => item.model_name === name);
                          return {
                            value: name,
                            label: name,
                            hint: match ? TASK_LABELS[match.task_type] ?? match.task_type : undefined,
                          };
                        }),
                      ]}
                      value={current ?? EMPTY_VALUE}
                      onValueChange={(value) =>
                        setRoleBinding(role.value, value === EMPTY_VALUE ? null : value)
                      }
                      placeholder={unsetLabel}
                      searchPlaceholder="搜索模型名…"
                      emptyText="目录里没有匹配的模型，可直接输入名称"
                      allowCustom
                      disabled={busy}
                    />
                    {!followsMain ? (
                      <p className="text-[11px] leading-relaxed text-[var(--muted-foreground)]">
                        独立端点用途，留空不会用主模型 —— 回退到环境变量配置，未配置则不可用。
                      </p>
                    ) : null}
                  </div>
                </div>
              );
            })}
          </div>
        </TabsContent>

        {/* ---------------------------- 账号池 tab ---------------------------- */}
        <TabsContent value="accounts" className="m-0">
          <LlmProviderCredentialPanel provider={provider} />
        </TabsContent>
      </div>
    </Tabs>
  );
}

export function LlmProviderDetailDialog({
  provider,
  tab,
  onTabChange,
  onClose,
}: {
  provider: LlmProvider | null;
  tab: ProviderDetailTab;
  onTabChange: (tab: ProviderDetailTab) => void;
  onClose: () => void;
}) {
  const open = provider !== null;

  return (
    <Dialog open={open} onOpenChange={(next) => (next ? undefined : onClose())}>
      <DialogContent className="flex max-h-[85vh] w-full max-w-[min(64rem,calc(100vw-2rem))] flex-col gap-0 overflow-hidden p-0">
        {provider ? (
          // key 保证切换提供商时重置用途草稿与发现面板状态
          <ProviderDetailBody key={provider.id} provider={provider} tab={tab} onTabChange={onTabChange} />
        ) : null}
      </DialogContent>
    </Dialog>
  );
}
