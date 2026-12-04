/**
 * 智能体「发布为应用 + Prompt 版本历史」面板（AgentFormDialog 的第 5 个 Tab）。
 *
 * 发布：生成不可猜测 slug → 公开聊天页 /app/{slug} + 嵌入 widget.js；
 * 版本：保存时后端/前端把当前配置快照存入 agent_profile_versions，
 * 可随时回滚（回滚会先给当前配置存快照，历史不被覆盖）。
 */
import { useState } from 'react';
import { copyText } from '../../lib/copyText';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { CheckCircle2, Copy, Globe, History, Loader2, RotateCcw, Unplug } from 'lucide-react';
import { toast } from 'sonner';
import { Button } from '../shadcn/button';
import { Input } from '../shadcn/input';
import { Label } from '../shadcn/label';
import { toastError } from '@/lib/errors';
import {
  getPublishedAgentStats,
  getPublishStatus,
  listProfileVersions,
  publishProfile,
  restoreProfileVersion,
  saveProfileVersion,
  unpublishProfile,
} from '@/services/llmopsService';

export const AgentPublishVersionPanel = ({ profileId }: { profileId: number }) => {
  const queryClient = useQueryClient();

  const statusQuery = useQuery({
    queryKey: ['llmops', 'publish', profileId],
    queryFn: () => getPublishStatus(profileId),
  });
  const versionsQuery = useQuery({
    queryKey: ['llmops', 'versions', profileId],
    queryFn: () => listProfileVersions(profileId),
  });
  // 用量统计只在已发布时拉（未发布后端返回 404）
  const statsQuery = useQuery({
    queryKey: ['llmops', 'publish-stats', profileId],
    queryFn: () => getPublishedAgentStats(profileId, 7),
    enabled: Boolean(statusQuery.data?.published),
  });

  const publishMutation = useMutation({
    mutationFn: (payload: {
      title: string; welcome: string; access_code: string;
      suggestions: string[]; theme: 'auto' | 'light' | 'dark';
      allow_upload: boolean; show_branding: boolean; daily_quota: number;
    }) =>
      publishProfile(profileId, payload),
    onSuccess: (data) => {
      toast.success(`已发布：${data.chat_url}`);
      void queryClient.invalidateQueries({ queryKey: ['llmops', 'publish', profileId] });
    },
    onError: (err: Error) => toast.error(toastError(err, '发布失败')),
  });

  const unpublishMutation = useMutation({
    mutationFn: () => unpublishProfile(profileId),
    onSuccess: () => {
      toast.success('已下线');
      void queryClient.invalidateQueries({ queryKey: ['llmops', 'publish', profileId] });
    },
    onError: (err: Error) => toast.error(toastError(err, '下线失败')),
  });

  const saveVersionMutation = useMutation({
    mutationFn: () => saveProfileVersion(profileId, '手动快照'),
    onSuccess: (data) => {
      toast.success(`已保存版本 v${data.version}`);
      void queryClient.invalidateQueries({ queryKey: ['llmops', 'versions', profileId] });
    },
    onError: (err: Error) => toast.error(toastError(err, '保存版本失败')),
  });

  const restoreMutation = useMutation({
    mutationFn: (version: number) => restoreProfileVersion(profileId, version),
    onSuccess: () => {
      toast.success('已回滚（回滚前配置已另存快照），重新打开编辑器可看到恢复的内容');
      void queryClient.invalidateQueries({ queryKey: ['llmops', 'versions', profileId] });
    },
    onError: (err: Error) => toast.error(toastError(err, '回滚失败')),
  });

  const copy = (text: string, label: string) => {
    void copyText(text).then((ok) => toast[ok ? 'success' : 'error'](ok ? `${label}已复制` : '复制失败'));
  };

  if (statusQuery.isLoading || versionsQuery.isLoading) {
    return <div className="flex h-32 items-center justify-center"><Loader2 className="animate-spin" /></div>;
  }

  const status = statusQuery.data;
  const versions = versionsQuery.data?.items ?? [];
  const chatUrl = status?.chat_url ? `${window.location.origin}${status.chat_url}` : null;
  const widgetCode = status?.chat_url
    ? `<script src="${window.location.origin}/api/v1/public/agents/${status.slug}/widget.js"></script>`
    : null;

  return (
    <div className="grid gap-4 lg:grid-cols-2">
      {/* 发布为应用 */}
      <div className="space-y-3 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-1)] p-4 shadow-sm">
        <div className="flex items-center justify-between">
          <h3 className="inline-flex items-center gap-1.5 text-sm font-semibold">
            <Globe size={15} /> 发布为独立应用
          </h3>
          {status?.published ? (
            <span className="inline-flex items-center gap-1 rounded-full border border-emerald-200 bg-emerald-50 px-2 py-0.5 text-xs font-medium text-emerald-700">
              <CheckCircle2 size={12} /> 已发布
            </span>
          ) : (
            <span className="rounded-full border border-[var(--border-subtle)] bg-[var(--surface-2)] px-2 py-0.5 text-xs text-[var(--muted-foreground)]">
              未发布
            </span>
          )}
        </div>
        <PublishForm
          key={status?.published ? `pub-${status.slug}` : 'unpub'}
          initial={status}
          onSubmit={(values) => publishMutation.mutate(values)}
          submitting={publishMutation.isPending}
        />
        {status?.published && chatUrl && (
          <div className="space-y-2 rounded-md bg-[var(--surface-2)] p-3">
            <div className="flex items-center gap-2">
              <Input readOnly className="h-8 flex-1 bg-[var(--surface-1)] text-xs" value={chatUrl} />
              <Button type="button" size="sm" variant="outline" className="gap-1" onClick={() => copy(chatUrl, '链接')}>
                <Copy size={13} /> 复制链接
              </Button>
            </div>
            <div className="flex items-center gap-2">
              <Input readOnly className="h-8 flex-1 bg-[var(--surface-1)] font-mono text-xs" value={widgetCode ?? ''} />
              <Button type="button" size="sm" variant="outline" className="gap-1" onClick={() => copy(widgetCode ?? '', '嵌入代码')}>
                <Copy size={13} /> 复制嵌入代码
              </Button>
            </div>
            <Button
              type="button"
              size="sm"
              variant="outline"
              className="w-full gap-1 text-rose-600"
              disabled={unpublishMutation.isPending}
              onClick={() => {
                if (window.confirm('下线后公开链接立即失效，确定下线？')) unpublishMutation.mutate();
              }}
            >
              <Unplug size={13} /> 下线应用
            </Button>
          </div>
        )}

        {/* 用量看板：近 7 天运行次数 / 对话数 / token（后端按 profile 聚合） */}
        {status?.published && (
          <details className="rounded-md border border-[var(--border-subtle)] bg-[var(--surface-1)] px-3 py-2">
            <summary className="cursor-pointer select-none text-xs font-medium text-[var(--muted-foreground)]">
              近 7 天用量
              {statsQuery.data ? ` · ${statsQuery.data.runs} 次运行 / ${statsQuery.data.conversations} 个对话` : ''}
            </summary>
            <div className="mt-2 border-t border-[var(--border-subtle)] pt-2">
              {statsQuery.isLoading ? (
                <div className="py-3 text-center text-xs text-[var(--muted-foreground)]">加载中…</div>
              ) : !statsQuery.data || statsQuery.data.runs === 0 ? (
                <div className="py-3 text-center text-xs text-[var(--muted-foreground)]">近 7 天暂无访问</div>
              ) : (
                <>
                  <div className="grid grid-cols-3 gap-2 text-center">
                    {[
                      { label: '运行次数', value: statsQuery.data.runs },
                      { label: '对话数', value: statsQuery.data.conversations },
                      { label: '消耗 token', value: statsQuery.data.tokens.toLocaleString('zh-CN') },
                    ].map((kpi) => (
                      <div key={kpi.label}>
                        <div className="text-lg font-semibold tabular-nums text-[var(--foreground)]">{kpi.value}</div>
                        <div className="text-[11px] text-[var(--muted-foreground)]">{kpi.label}</div>
                      </div>
                    ))}
                  </div>
                  {statsQuery.data.daily.length > 0 && (
                    <div className="mt-3 space-y-1">
                      {statsQuery.data.daily.map((d) => {
                        const max = Math.max(...statsQuery.data!.daily.map((x) => x.tokens), 1);
                        return (
                          <div key={d.date} className="flex items-center gap-2 text-[11px]">
                            <span className="w-20 shrink-0 tabular-nums text-[var(--muted-foreground)]">{d.date.slice(5)}</span>
                            <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-[var(--surface-3)]">
                              <div
                                className="h-full rounded-full bg-[var(--primary)]"
                                style={{ width: `${Math.max(2, (d.tokens / max) * 100)}%` }}
                              />
                            </div>
                            <span className="w-14 shrink-0 text-right tabular-nums text-[var(--muted-foreground)]">
                              {d.tokens >= 1000 ? `${(d.tokens / 1000).toFixed(1)}k` : d.tokens}
                            </span>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </>
              )}
            </div>
          </details>
        )}
      </div>

      {/* 版本历史 */}
      <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-1)] p-4 shadow-sm">
        <div className="mb-3 flex items-center justify-between">
          <h3 className="inline-flex items-center gap-1.5 text-sm font-semibold">
            <History size={15} /> Prompt 版本历史
          </h3>
          <Button
            type="button"
            size="sm"
            variant="outline"
            className="gap-1"
            disabled={saveVersionMutation.isPending}
            onClick={() => saveVersionMutation.mutate()}
          >
            {saveVersionMutation.isPending ? <Loader2 size={13} className="animate-spin" /> : null}
            保存当前为版本
          </Button>
        </div>
        {versions.length === 0 ? (
          <div className="rounded-md bg-[var(--surface-2)] p-4 text-center text-sm text-[var(--muted-foreground)]">
            还没有版本快照 —— 改提示词前先存一版，改坏了随时回滚
          </div>
        ) : (
          <div className="max-h-72 space-y-1.5 overflow-y-auto">
            {versions.map((v) => (
              <div key={v.id} className="flex items-center gap-2 rounded-md bg-[var(--surface-2)] px-3 py-2">
                <span className="text-sm font-semibold">v{v.version}</span>
                <span className="truncate text-xs text-[var(--muted-foreground)]">{v.note || '—'}</span>
                <span className="ml-auto shrink-0 text-xs text-[var(--muted-foreground)]">
                  {v.created_at ? new Date(v.created_at).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }) : ''}
                </span>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  className="h-7 gap-1 px-2 text-xs"
                  disabled={restoreMutation.isPending}
                  onClick={() => {
                    if (window.confirm(`回滚到 v${v.version}？当前配置会先自动存为快照。`)) {
                      restoreMutation.mutate(v.version);
                    }
                  }}
                >
                  <RotateCcw size={12} /> 回滚
                </Button>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
};

const PublishForm = ({
  initial,
  onSubmit,
  submitting,
}: {
  initial?: {
    published: boolean;
    config: {
      title: string; welcome: string; has_access_code: boolean;
      suggestions?: string[]; theme?: string; allow_upload?: boolean;
      show_branding?: boolean; daily_quota?: number;
    };
  };
  onSubmit: (values: {
    title: string; welcome: string; access_code: string;
    suggestions: string[]; theme: 'auto' | 'light' | 'dark';
    allow_upload: boolean; show_branding: boolean; daily_quota: number;
  }) => void;
  submitting: boolean;
}) => {
  const [title, setTitle] = useState(initial?.config.title ?? '');
  const [welcome, setWelcome] = useState(initial?.config.welcome ?? '');
  const [accessCode, setAccessCode] = useState('');
  const [suggestionsText, setSuggestionsText] = useState(
    (initial?.config.suggestions ?? []).join('\n'),
  );
  const [theme, setTheme] = useState<'auto' | 'light' | 'dark'>(
    (initial?.config.theme as 'auto' | 'light' | 'dark') || 'auto',
  );
  const [allowUpload, setAllowUpload] = useState(Boolean(initial?.config.allow_upload));
  const [showBranding, setShowBranding] = useState(initial?.config.show_branding !== false);
  const [dailyQuota, setDailyQuota] = useState(String(initial?.config.daily_quota || ''));

  return (
    <div className="space-y-2.5">
      <div className="space-y-1.5">
        <Label className="text-xs">应用标题</Label>
        <Input className="h-8" placeholder="默认用智能体名称" value={title} onChange={(e) => setTitle(e.target.value)} />
      </div>
      <div className="space-y-1.5">
        <Label className="text-xs">欢迎语</Label>
        <Input
          className="h-8"
          placeholder="访客打开页面看到的第一句话"
          value={welcome}
          onChange={(e) => setWelcome(e.target.value)}
        />
      </div>
      <div className="space-y-1.5">
        <Label className="text-xs">访问码（可选，留空 = 任何人可访问）</Label>
        <Input
          className="h-8"
          type="password"
          placeholder={initial?.config.has_access_code ? '已设置（输入新值可更换）' : '设置后访客需输入访问码'}
          value={accessCode}
          onChange={(e) => setAccessCode(e.target.value)}
        />
      </div>
      <div className="space-y-1.5">
        <Label className="text-xs">建议追问（每行一条，最多 6 条）</Label>
        <textarea
          className="min-h-[64px] w-full rounded-md border border-[var(--border-subtle)] bg-[var(--surface-1)] px-2 py-1.5 text-xs text-[var(--foreground)] outline-none focus:border-[var(--ring)]"
          placeholder={'这个应用能做什么？\n帮我总结一下'}
          value={suggestionsText}
          onChange={(e) => setSuggestionsText(e.target.value)}
        />
      </div>
      <div className="grid grid-cols-2 gap-2">
        <div className="space-y-1.5">
          <Label className="text-xs">页面主题</Label>
          <select
            className="h-8 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--surface-1)] px-2 text-xs text-[var(--foreground)]"
            value={theme}
            onChange={(e) => setTheme(e.target.value as 'auto' | 'light' | 'dark')}
          >
            <option value="auto">跟随系统</option>
            <option value="light">浅色</option>
            <option value="dark">深色</option>
          </select>
        </div>
        <div className="space-y-1.5">
          <Label className="text-xs">每日额度（token，0 = 用平台默认）</Label>
          <Input
            className="h-8"
            type="number"
            min={0}
            placeholder="0"
            value={dailyQuota}
            onChange={(e) => setDailyQuota(e.target.value)}
          />
        </div>
      </div>
      <div className="flex flex-col gap-1.5">
        <label className="flex cursor-pointer items-center gap-2 text-xs text-[var(--foreground)]">
          <input type="checkbox" checked={allowUpload} onChange={(e) => setAllowUpload(e.target.checked)} />
          允许访客上传附件
        </label>
        <label className="flex cursor-pointer items-center gap-2 text-xs text-[var(--foreground)]">
          <input type="checkbox" checked={showBranding} onChange={(e) => setShowBranding(e.target.checked)} />
          显示「由 AgenticOS 驱动」标识
        </label>
      </div>
      <Button
        type="button"
        size="sm"
        className="w-full gap-1"
        disabled={submitting}
        onClick={() => onSubmit({
          title,
          welcome,
          access_code: accessCode,
          suggestions: suggestionsText.split('\n').map((s) => s.trim()).filter(Boolean).slice(0, 6),
          theme,
          allow_upload: allowUpload,
          show_branding: showBranding,
          daily_quota: Math.max(0, Number(dailyQuota) || 0),
        })}
      >
        {submitting ? <Loader2 size={13} className="animate-spin" /> : <Globe size={13} />}
        {initial?.published ? '更新发布配置' : '立即发布'}
      </Button>
    </div>
  );
};

export default AgentPublishVersionPanel;
