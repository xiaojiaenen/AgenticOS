/**
 * 提供商的模型目录与用途绑定。
 *
 * 存在的理由：上游的「模型 ID」和「请求体要填的模型名」经常不是同一个东西
 * （上游常见 `qwen3.6-35b` vs `Qwen3.6-35B-A3B`）。靠人手填只有一个结局 ——
 * 调用时报 404 `Model Not Exist`，而界面上完全看不出是名字写错了。
 *
 * 所以这一屏做三件事：
 *   1. **从上游同步清单**（企业网关是公开注册表，OpenAI 兼容是 /models）；
 *   2. **让模型名可选而不是可背**；
 *   3. **按用途绑定** —— 对话 / 轻任务 / 文生图 / 向量化各用一个模型。
 *      企业网关的资源是按模型配的，混用会白烧额度。
 */
import { useEffect, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { ColumnDef } from '@tanstack/react-table';
import { toast } from 'sonner';
import { AlertTriangle, Loader2, RefreshCw, Save, Trash2 } from 'lucide-react';
import { Button } from '@/components/shadcn/button';
import { Combobox } from '@/components/shadcn/combobox';
import { DataTable } from './data-table';
import { StatusPill } from './shared';
import {
  deleteProviderModel,
  discoverProviderModels,
  listProviderModels,
  updateProviderRoles,
  type DiscoveredModel,
  type LlmProvider,
} from '@/services/llmProviderService';
import { toastError } from '../../lib/errors';

/** 引用稳定的空数组：直接写 ``?? []`` 会让 useMemo 的依赖每次渲染都变 */
const NO_MODELS: DiscoveredModel[] = [];

const TASK_LABELS: Record<string, string> = {
  'text-generation': '文本生成',
  'image-text-to-text': '图像理解',
  'text-to-image': '文生图',
  'any-to-any': '多模态',
};

/** 用途说明。和 presets.MODEL_ROLES 保持一致，措辞面向使用者而非开发者。
 *
 * 已移除 reasoner / vision：它们没有任何运行时消费方，绑了不生效，
 * 留着只会让人以为配好了。需要时再加回，但必须同时接上消费方。 */
const ROLE_HINTS: Record<string, string> = {
  chat: '主对话与 Agent 编排，质量最敏感',
  fast: '会话标题、摘要、提示词润色等轻任务',
  image: '文生图',
  embedding: '知识库检索、记忆召回的文本向量化',
};

/** 留空时**不会**回退主模型的角色，placeholder 要说明真实行为。
 *
 * image / embedding 走独立端点（/images/generations、/embeddings），
 * 主模型做不了这些事，所以「跟随主模型」对它们是误导。
 * 权威来源是后端 role_options[].follows_main，这里只是兜底默认值。 */
const NON_FOLLOWING_ROLES = new Set(['image', 'embedding']);

const EMPTY_VALUE = '__unset__';

/** 模型目录列定义：外观统一交给 DataTable（骨架/斑马纹/行 hover 与其它管理页一致） */
function buildModelColumns(
  onDelete: (id: number) => void,
  deleting: boolean,
): ColumnDef<DiscoveredModel, unknown>[] {
  return [
    {
      id: 'model_name',
      header: '请求体里的模型名',
      cell: ({ row }) => (
        <span className="font-mono font-semibold text-[var(--foreground)]">
          {row.original.model_name}
        </span>
      ),
    },
    {
      id: 'model_key',
      header: '上游 ID',
      cell: ({ row }) => (
        <span className="font-mono text-[var(--muted-foreground)]">{row.original.model_key}</span>
      ),
    },
    {
      id: 'task_type',
      header: '类型',
      cell: ({ row }) => (
        <span className="font-medium text-[var(--muted-foreground)]">
          {TASK_LABELS[row.original.task_type ?? ''] ?? row.original.task_type ?? '—'}
        </span>
      ),
    },
    {
      id: 'context',
      header: '上下文',
      cell: ({ row }) => (
        <span className="font-medium text-[var(--muted-foreground)]">
          {row.original.max_tokens ? Math.round(row.original.max_tokens / 1024) + 'K' : '—'}
        </span>
      ),
    },
    {
      id: 'actions',
      header: '',
      meta: { align: 'right' },
      cell: ({ row }) => (
        <Button
          size="sm"
          variant="ghost"
          className="text-red-600 hover:text-red-700 dark:text-red-400"
          onClick={() => onDelete(row.original.id)}
          disabled={deleting}
        >
          <Trash2 className="h-3.5 w-3.5" />
        </Button>
      ),
    },
  ];
}

export function LlmProviderModelPanel({ provider }: { provider: LlmProvider }) {
  const queryClient = useQueryClient();
  const [roles, setRoles] = useState<Record<string, string>>({});
  const [dirty, setDirty] = useState(false);

  const modelsQuery = useQuery({
    queryKey: ['admin', 'llm-provider-models', provider.id],
    queryFn: () => listProviderModels(provider.id),
  });

  const models = modelsQuery.data?.items ?? NO_MODELS;
  const roleOptions = modelsQuery.data?.role_options ?? [];

  /** 目录里的模型名去重：同一 name 可能有 base / thinking 两个入口 */
  const modelNames = useMemo(
    () => Array.from(new Set(models.map((item) => item.model_name))).sort(),
    [models],
  );

  useEffect(() => {
    if (modelsQuery.data && !dirty) {
      setRoles(modelsQuery.data.roles ?? {});
    }
  }, [modelsQuery.data, dirty]);

  const invalidate = () => {
    void queryClient.invalidateQueries({
      queryKey: ['admin', 'llm-provider-models', provider.id],
    });
  };

  const discoverMutation = useMutation({
    mutationFn: () => discoverProviderModels(provider.id, true),
    onSuccess: (result) => {
      if (result.ok) {
        // 三个数都要显示：同步现在是「完全对齐上游」，除了新增/更新还会删掉
        // 上游已下架的模型。只报「新增 N」会让用户以为同步只做加法。
        const parts = [`新增 ${result.added}`, `更新 ${result.updated}`];
        if (result.removed > 0) parts.push(`移除 ${result.removed}`);
        toast.success(`已同步 ${result.models.length} 个模型（${parts.join(' / ')}）`);

        // 被删模型若正被用途绑定，后端已同步清空那些绑定 —— 必须明确告知，
        // 否则用户下次调用发现「怎么不走我配的模型了」却找不到原因。
        if (result.cleared_roles?.length) {
          toast.warning(
            `模型已下架，以下用途绑定被重置为「跟随主模型」：${result.cleared_roles.join('、')}`,
            { duration: 8000 },
          );
        }
        // 主模型被上游下架时后端已自动切到目录里的第一个文本模型 ——
        // 必须明确告知，否则对话突然换模型、用户完全不知道为什么。
        if (result.primary_replaced) {
          toast.warning(
            `主模型「${result.primary_replaced}」已下架，已自动切换到当前目录中的第一个文本模型。请到「基本信息」确认是否符合预期。`,
            { duration: 10000 },
          );
        }
        setDirty(false);
        invalidate();
      } else {
        toast.error(result.meta?.message || '同步失败');
      }
    },
    onError: (err: Error) => toast.error(toastError(err, '同步失败')),
  });

  const saveRolesMutation = useMutation({
    mutationFn: () => updateProviderRoles(provider.id, roles),
    onSuccess: () => {
      toast.success('用途绑定已保存');
      setDirty(false);
      invalidate();
      void queryClient.invalidateQueries({ queryKey: ['admin', 'llm-providers'] });
    },
    onError: (err: Error) => toast.error(toastError(err, '保存失败')),
  });

  const deleteModelMutation = useMutation({
    mutationFn: (modelId: number) => deleteProviderModel(provider.id, modelId),
    onSuccess: () => {
      toast.success('已从目录移除');
      invalidate();
    },
    onError: (err: Error) => toast.error(toastError(err, '删除失败')),
  });

  const modelColumns = useMemo(
    () =>
      buildModelColumns((id) => deleteModelMutation.mutate(id), deleteModelMutation.isPending),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [deleteModelMutation.isPending],
  );

  const setRole = (role: string, value: string) => {
    setDirty(true);
    setRoles((prev) => {
      const next = { ...prev };
      if (value === EMPTY_VALUE) delete next[role];
      else next[role] = value;
      return next;
    });
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm font-semibold text-[var(--foreground)]">模型目录</span>
        {modelsQuery.isLoading ? (
          <Loader2 className="h-3.5 w-3.5 animate-spin text-[var(--muted-foreground)]" />
        ) : (
          <StatusPill tone={models.length > 0 ? 'info' : 'inactive'}>
            {models.length} 个模型
          </StatusPill>
        )}
        <Button
          size="sm"
          variant="outline"
          onClick={() => discoverMutation.mutate()}
          disabled={discoverMutation.isPending}
        >
          {discoverMutation.isPending ? (
            <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
          ) : (
            <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
          )}
          从上游同步
        </Button>
        {provider.preset ? (
          <span className="text-xs font-medium text-[var(--muted-foreground)]">
            预设：{provider.preset}
          </span>
        ) : null}
      </div>

      {models.length === 0 && !modelsQuery.isLoading ? (
        <p className="rounded-lg border border-dashed border-[var(--border-subtle)] px-3.5 py-4 text-xs font-medium text-[var(--muted-foreground)]">
          还没有同步过模型。点「从上游同步」会按提供商配置的探测方式拉取清单
          （企业网关常是站点下的静态注册表，而不是 /models）。
        </p>
      ) : (
        <DataTable
          columns={modelColumns}
          data={models}
          pageSize={15}
          isLoading={modelsQuery.isLoading}
          className="rounded-lg border border-[var(--border-subtle)] [&_table]:text-xs"
        />
      )}

      <div className="space-y-2.5 rounded-lg border border-[var(--border-subtle)] p-3.5">
        <div>
          <p className="text-sm font-semibold text-[var(--foreground)]">按用途绑定模型</p>
          <p className="text-xs font-medium text-[var(--muted-foreground)]">
            留空表示「跟随主模型」。只有在你确实想区分时再绑 —— 大多数部署一个模型就够。
          </p>
        </div>

        {modelNames.length === 0 ? (
          <p className="flex items-start gap-1.5 text-xs font-medium text-amber-700 dark:text-amber-300">
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span>先同步模型目录，才有可选的名字（也可以直接在主表单里手填模型名）。</span>
          </p>
        ) : null}

        <div className="grid gap-2 sm:grid-cols-2">
          {roleOptions.map((role) => {
            // 后端 role_options[].follows_main 是权威来源；老响应没有该字段时
            // 按 NON_FOLLOWING_ROLES 兜底，避免文案回退成误导性的「跟随主模型」。
            const followsMain = role.follows_main ?? !NON_FOLLOWING_ROLES.has(role.value);
            const unsetLabel = followsMain ? '跟随主模型' : '未绑定（用环境变量配置）';
            const current = roles[role.value];
            return (
              <div key={role.value} className="grid gap-1.5">
                <div className="flex flex-wrap items-baseline gap-1.5">
                  <span className="text-xs font-semibold text-[var(--foreground)]">{role.label}</span>
                  <span className="text-[11px] font-medium text-[var(--muted-foreground)]">
                    {ROLE_HINTS[role.value] ?? ''}
                  </span>
                </div>
                <Combobox
                  aria-label={`${role.label}使用的模型`}
                  options={[
                    { value: EMPTY_VALUE, label: unsetLabel },
                    ...modelNames.map((name) => ({ value: name, label: name })),
                  ]}
                  value={current ?? EMPTY_VALUE}
                  onValueChange={(value) => setRole(role.value, value)}
                  placeholder={unsetLabel}
                  searchPlaceholder="搜索模型名…"
                  emptyText="目录里没有匹配的模型"
                />
                {!followsMain ? (
                  <p className="text-[11px] leading-relaxed text-[var(--muted-foreground)]">
                    该用途走独立端点，留空不会用主模型 —— 会回退到环境变量配置，未配置则不可用。
                  </p>
                ) : null}
              </div>
            );
          })}
        </div>

        <Button
          size="sm"
          onClick={() => saveRolesMutation.mutate()}
          disabled={saveRolesMutation.isPending || !dirty}
        >
          {saveRolesMutation.isPending ? (
            <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
          ) : (
            <Save className="mr-1.5 h-3.5 w-3.5" />
          )}
          保存绑定
        </Button>
      </div>
    </div>
  );
}
