import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Button } from '@/components/shadcn/button';
import {
  getModelConfig,
  setModelConfig,
  listLlmProviders,
  type ModelConfigItem,
} from '@/services/llmProviderService';

const TABS = [
  {
    key: 'llm' as const,
    label: 'LLM',
    hint: '主对话与轻量任务使用的大模型',
    roles: [
      { role: 'chat', label: '主对话（Agent 编排）' },
      { role: 'fast', label: '轻量任务（标题 / 摘要 / 润色）' },
    ],
  },
  {
    key: 'image' as const,
    label: '生图',
    hint: '文生图与图生图 / 编辑模型',
    roles: [
      { role: 'image', label: '文生图' },
      { role: 'image_edit', label: '图生图 / 编辑' },
    ],
  },
  {
    key: 'embedding' as const,
    label: '嵌入',
    hint: '知识库检索与记忆召回使用的向量模型',
    roles: [{ role: 'embedding', label: '向量化（知识库 / 记忆）' }],
  },
];

export function ModelConfigPanel() {
  const [tab, setTab] = useState<'llm' | 'image' | 'embedding'>('llm');
  const qc = useQueryClient();
  const configQ = useQuery({ queryKey: ['model-config'], queryFn: getModelConfig });
  const providersQ = useQuery({ queryKey: ['llm-providers-all'], queryFn: listLlmProviders });

  const [editing, setEditing] = useState<{ role: string; label: string } | null>(null);
  const [providerId, setProviderId] = useState<number | ''>('');
  const [model, setModel] = useState('');

  const save = useMutation({
    mutationFn: setModelConfig,
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['model-config'] });
      setEditing(null);
    },
  });

  const providers = providersQ.data?.items ?? [];
  const tabDef = TABS.find((t) => t.key === tab)!;
  const data = (configQ.data?.[tab] ?? {}) as Record<string, ModelConfigItem>;

  const openEdit = (role: string, label: string) => {
    const cur = data[role];
    setEditing({ role, label });
    setProviderId(cur?.provider_id ?? (providers[0]?.id ?? ''));
    setModel(cur?.model ?? '');
  };

  return (
    <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-1)]">
      <div className="flex items-center justify-between border-b border-[var(--border-subtle)] px-4 py-3">
        <div>
          <div className="text-sm font-semibold text-[var(--foreground)]">模型配置</div>
          <div className="mt-0.5 text-[11px] text-[var(--muted-foreground)]">
            按用途分别选择提供商与模型；修改即时生效（写入数据库，无需重启）
          </div>
        </div>
        <div className="flex gap-1 rounded-md bg-[var(--surface-2)] p-1">
          {TABS.map((t) => (
            <button
              key={t.key}
              type="button"
              onClick={() => setTab(t.key)}
              className={`rounded px-3 py-1 text-xs font-medium transition-colors ${
                tab === t.key
                  ? 'bg-[var(--surface-1)] text-[var(--foreground)] shadow-sm'
                  : 'text-[var(--muted-foreground)] hover:text-[var(--foreground)]'
              }`}
            >
              {t.label}
            </button>
          ))}
        </div>
      </div>

      <div className="px-4 py-3">
        <div className="mb-2 text-[11px] text-[var(--muted-foreground)]">{tabDef.hint}</div>
        <div className="space-y-2">
          {tabDef.roles.map((r) => {
            const cur = data[r.role];
            return (
              <div
                key={r.role}
                className="flex items-center gap-3 rounded-md border border-[var(--border-subtle)] bg-[var(--surface-0)] px-3 py-2"
              >
                <div className="w-44 shrink-0 text-xs font-medium text-[var(--foreground)]">{r.label}</div>
                <div className="min-w-0 flex-1 text-xs">
                  {cur ? (
                    <span className="text-[var(--foreground)]">
                      {cur.provider_name}
                      <span className="mx-1.5 text-[var(--muted-foreground)]">·</span>
                      <span className="font-mono text-[11px]">{cur.model}</span>
                      <span className="ml-2 rounded bg-[var(--surface-2)] px-1.5 py-0.5 text-[10px] text-[var(--muted-foreground)]">
                        {cur.provider_type_label}
                      </span>
                    </span>
                  ) : (
                    <span className="text-[var(--muted-foreground)]">未配置（回退主模型或不可用）</span>
                  )}
                </div>
                <Button variant="outline" size="sm" className="h-7 px-2 text-[11px]" onClick={() => openEdit(r.role, r.label)}>
                  更换
                </Button>
              </div>
            );
          })}
        </div>
      </div>

      {editing ? (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40" onClick={() => setEditing(null)}>
          <div
            className="w-[480px] rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-1)] p-5 shadow-xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="mb-1 text-sm font-semibold text-[var(--foreground)]">配置「{editing.label}」</div>
            <div className="mb-3 text-[11px] text-[var(--muted-foreground)]">
              选择一个提供商并填写模型名（提供商自身的 base_url / API key 会被使用）
            </div>
            <label className="mb-1 block text-[11px] font-medium text-[var(--muted-foreground)]">提供商</label>
            <select
              value={providerId}
              onChange={(e) => setProviderId(Number(e.target.value))}
              className="mb-3 w-full rounded-md border border-[var(--border-medium)] bg-[var(--surface-0)] px-2 py-1.5 text-xs text-[var(--foreground)]"
            >
              <option value="">请选择提供商</option>
              {providers.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}（{p.provider_type_label}）
                </option>
              ))}
            </select>
            <label className="mb-1 block text-[11px] font-medium text-[var(--muted-foreground)]">模型名</label>
            <input
              value={model}
              onChange={(e) => setModel(e.target.value)}
              placeholder="例如 deepseek-ai/DeepSeek-V4.1-Flash"
              className="mb-4 w-full rounded-md border border-[var(--border-medium)] bg-[var(--surface-0)] px-2 py-1.5 font-mono text-xs text-[var(--foreground)]"
            />
            {save.isError ? (
              <div className="mb-2 text-[11px] text-rose-500">{(save.error as Error)?.message ?? '保存失败'}</div>
            ) : null}
            <div className="flex justify-end gap-2">
              <Button variant="outline" size="sm" className="h-8" onClick={() => setEditing(null)}>
                取消
              </Button>
              <Button
                size="sm"
                className="h-8"
                disabled={!providerId || !model.trim() || save.isPending}
                onClick={() => save.mutate({ role: editing.role, provider_id: Number(providerId), model: model.trim() })}
              >
                {save.isPending ? '保存中…' : '保存'}
              </Button>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}
