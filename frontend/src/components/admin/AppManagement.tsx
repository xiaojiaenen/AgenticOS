/**
 * 网站应用化管理面板（docs/research/网站应用化设计.md 步骤 1+2 的前端承载）。
 *
 * 之前后端 16 个端点全齐但无 UI——管理员只能裸调 API。本面板承载完整工作流：
 *
 *   创建应用（secret 仅本次返回） → AI 生成 manifest 草稿（业务描述）→
 *   编辑 manifest → 提交（自动生成 plan）→ 审批（逐项收紧 / 全批 / 拒绝）→
 *   生效版本查看
 *
 * 面向「应用开发者」的接入说明（SDK 用法）内嵌在详情抽屉，管理员看完即可
 * 转发给建站用户。
 */
import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  BookOpen, Check, Copy, Database, FileCode, KeyRound, Loader2, Pencil, Plus,
  RefreshCw, ScrollText, Shield, ShieldAlert, Sparkles, Users, X,
} from 'lucide-react';
import { apiFetch } from '../../services/apiClient';
import { listUsers } from '../../services/userService';
import { toast } from 'sonner';
import { toastError } from '../../lib/errors';
import { usePermission } from '../../hooks/usePermission';
import { copyText } from '../../lib/copyText';

type AppItem = {
  id: string;
  name: string;
  slug: string;
  status: string;
  owner_user_id: number | null;
  has_manifest: boolean;
  has_pending_manifest: boolean;
  created_at: string | null;
  updated_at: string | null;
};

type PlanItem = {
  op: string; // ~ + = !
  path: string;
  detail: string;
  risk?: boolean;
  old?: unknown;
  new?: unknown;
};

const OP_LABEL: Record<string, { label: string; cls: string }> = {
  '~': { label: '修改', cls: 'bg-amber-50 text-amber-700 dark:bg-amber-500/10 dark:text-amber-300' },
  '+': { label: '新增', cls: 'bg-emerald-50 text-emerald-700 dark:bg-emerald-500/10 dark:text-emerald-300' },
  '=': { label: '不变', cls: 'bg-zinc-100 text-zinc-500 dark:bg-zinc-500/10 dark:text-zinc-400' },
  '!': { label: '风险', cls: 'bg-rose-50 text-rose-700 dark:bg-rose-500/10 dark:text-rose-300' },
};

const statusLabel = (s: string): string =>
  ({ draft: '草稿', pending: '待审批', deployed: '已生效', rejected: '已拒绝', cancelled: '已取消' }[s] ?? s);

const timeOf = (v: string | null): string =>
  v ? new Date(v).toLocaleString('zh-CN', { hour12: false }) : '—';

/** 应用终端用户接入说明（管理员复制给建站用户） */
function sdkUsageMarkdown(app: AppItem): string {
  return [
    `## 在生成的网站里使用数据（${app.name}）`,
    '',
    '页面里引入一行脚本：',
    '',
    '```html',
    `<script src="/sdk/agenticos.js"></script>`,
    '```',
    '',
    '登录方式以 manifest `auth.mode` 为准：',
    '',
    '- **platform（AgenticOS 平台账号，唯一登录方式）**：站点与平台同源，直接复用登录态；未登录跳平台登录页。',
    '```js',
    `await AgenticOS.auth.platform('${app.slug}').catch(() => {`,
    `  location.href = '/login?redirect=' + encodeURIComponent(location.href);`,
    `});`,
    '```',
    '',
    '> 应用自有账号（邮箱+密码）已停用，不要自建注册/登录表单。',
    '',
    '读写数据（权限由平台判，前端不用写 if）：',
    '',
    '```js',
    `const list = await AgenticOS.data.feedback.list({ env: 'prod' });`,
    `await AgenticOS.data.feedback.create({ title: '…' });`,
    '```',
    '',
    '> 数据端点：`/api/v1/apps/' + app.slug + '/data/<model>`（应用 id 与 slug 均可）；',
    '> 访问范围（所有平台用户 / 白名单）在「详情 → 访问控制」里设置。',
  ].join('\n');
}

export const AppManagement: React.FC = () => {
  // 白名单搜索平台用户需要 user:view（后端只读查询点）；本页门槛是
  // gallery:manage，不自动包含用户查询权，所以必须显式判断。
  const { can } = usePermission();
  const [apps, setApps] = useState<AppItem[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // 新建应用（showCreate = 对话框开关；creating = 请求进行中，两者必须分离——
  // 否则对话框一打开按钮就永久 disabled）
  const [showCreate, setShowCreate] = useState(false);
  const [creating, setCreating] = useState(false);
  const [newName, setNewName] = useState('');
  const [newSlug, setNewSlug] = useState('');
  const [createdSecret, setCreatedSecret] = useState<{ name: string; slug: string; secret: string } | null>(null);

  // manifest 编辑器（新建后或对已有应用提交新版本）
  const [editing, setEditing] = useState<{ app: AppItem; manifestText: string; brief: string; aiLoading: boolean } | null>(null);

  // plan 审批
  const [reviewing, setReviewing] = useState<{ app: AppItem; plan: PlanItem[] } | null>(null);
  const [approvedPaths, setApprovedPaths] = useState<Set<string> | null>(null); // null = 全部批准
  const [deciding, setDeciding] = useState(false);

  // 详情（SDK 用法 + 生效 manifest）
  const [detail, setDetail] = useState<{ app: AppItem; manifest: Record<string, unknown> | null } | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  // 详情抽屉当前章节（左侧导航切换）
  const [detailSection, setDetailSection] = useState<
    'access' | 'members' | 'data' | 'audit' | 'sdk' | 'manifest'
  >('access');

  // 访问控制（谁能进）：all = 所有平台用户；allowlist = 指定成员
  type AccessUser = { id: number; email: string; name: string };
  const [accessMode, setAccessMode] = useState<'all' | 'allowlist'>('all');
  const [accessUsers, setAccessUsers] = useState<AccessUser[]>([]);
  const [accessSaving, setAccessSaving] = useState(false);
  const [userQuery, setUserQuery] = useState('');
  const [userResults, setUserResults] = useState<AccessUser[]>([]);

  // 应用管理页：成员与角色 / 数据浏览 / 审计
  type MemberRow = {
    app_user_id: number;
    platform_user_id: number | null;
    email: string;
    display_name: string;
    platform_role: string | null;
    roles: string[];
    is_active: boolean;
    created_at: string | null;
  };
  type RecordRow = { id: string; owner_id: string | null; data: Record<string, unknown>; created_at: string | null; updated_at: string | null };
  type AuditRow = { id: number; action: string; result: string; actor_email: string | null; detail: Record<string, unknown>; created_at: string | null };
  const [members, setMembers] = useState<MemberRow[]>([]);
  const [recordsModel, setRecordsModel] = useState('');
  const [recordsEnv, setRecordsEnv] = useState<'prod' | 'dev'>('prod');
  const [records, setRecords] = useState<{ items: RecordRow[]; total: number } | null>(null);
  const [auditRows, setAuditRows] = useState<AuditRow[]>([]);
  const [mgmtLoading, setMgmtLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const body = await apiFetch<{ items: AppItem[]; count: number }>('/api/v1/admin/apps');
      setApps(body.items);
    } catch (err) {
      setError(toastError(err, '加载应用列表失败'));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const createApp = useCallback(async () => {
    if (!newName.trim() || !newSlug.trim()) {
      toast.error('名称与 slug 必填（slug：小写字母/数字/连字符）');
      return;
    }
    setCreating(true);
    try {
      const body = await apiFetch<{ app: AppItem; secret_key: string }>('/api/v1/admin/apps', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: newName.trim(), slug: newSlug.trim() }),
      });
      // secret 明文仅本次返回——展示复制区，关闭后无法再取
      setCreatedSecret({ name: body.app.name, slug: body.app.slug, secret: body.secret_key });
      setNewName('');
      setNewSlug('');
      setCreating(false);
      setShowCreate(false);
      void load();
    } catch (err) {
      toast.error(toastError(err, '创建应用失败'));
      setCreating(false);
    }
  }, [newName, newSlug, load]);

  const openEditor = useCallback((app: AppItem) => {
    setEditing({ app, manifestText: '', brief: '', aiLoading: false });
  }, []);

  const aiDraft = useCallback(async () => {
    if (!editing || !editing.brief.trim()) {
      toast.error('先写一句业务描述（要做什么、谁能看、谁能改）');
      return;
    }
    setEditing((prev) => (prev ? { ...prev, aiLoading: true } : prev));
    try {
      const body = await apiFetch<{ requirements_md: string; manifest: Record<string, unknown> }>(
        '/api/v1/admin/apps/manifest/draft',
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ brief: editing.brief.trim() }),
        },
      );
      setEditing((prev) =>
        prev
          ? {
              ...prev,
              manifestText: JSON.stringify(body.manifest, null, 2),
              aiLoading: false,
            }
          : prev,
      );
      toast.success('AI 草稿已生成（仍需提交 → 审批生效）');
    } catch (err) {
      toast.error(toastError(err, 'AI 生成失败'));
      setEditing((prev) => (prev ? { ...prev, aiLoading: false } : prev));
    }
  }, [editing]);

  const submitManifest = useCallback(
    async (app: AppItem, manifestText: string) => {
      let manifest: unknown;
      try {
        manifest = JSON.parse(manifestText);
      } catch {
        toast.error('manifest 不是合法 JSON');
        return;
      }
      try {
        await apiFetch(`/api/v1/admin/apps/${app.id}/manifest`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ manifest }),
        });
        toast.success('已提交，生成变更计划待审批');
        setEditing(null);
        void load();
      } catch (err) {
        toast.error(toastError(err, '提交失败'));
      }
    },
    [load],
  );

  const openReview = useCallback(
    async (app: AppItem) => {
      try {
        const body = await apiFetch<{ plan: PlanItem[] }>(`/api/v1/admin/apps/${app.id}/plan`);
        setReviewing({ app, plan: body.plan });
        setApprovedPaths(null);
      } catch (err) {
        toast.error(toastError(err, '读取变更计划失败'));
      }
    },
    [],
  );

  const decide = useCallback(
    async (app: AppItem, approve: boolean) => {
      setDeciding(true);
      try {
        if (approve) {
          await apiFetch(`/api/v1/admin/apps/${app.id}/approve`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(
              approvedPaths ? { approved_paths: [...approvedPaths] } : {},
            ),
          });
          toast.success('已批准并生效');
        } else {
          await apiFetch(`/api/v1/admin/apps/${app.id}/reject`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ reason: '管理员拒绝' }),
          });
          toast.success('已拒绝');
        }
        setReviewing(null);
        void load();
      } catch (err) {
        toast.error(toastError(err, '审批操作失败'));
      } finally {
        setDeciding(false);
      }
    },
    [approvedPaths, load],
  );

  const loadRecords = useCallback(async (appId: string, model: string, env: 'prod' | 'dev') => {
    if (!model) {
      setRecords(null);
      return;
    }
    try {
      const body = await apiFetch<{ items: RecordRow[]; total: number }>(
        `/api/v1/admin/apps/${appId}/records?model=${encodeURIComponent(model)}&env=${env}&limit=20`,
      );
      setRecords({ items: body.items, total: body.total });
    } catch {
      setRecords(null);
    }
  }, []);

  const updateMemberRoles = useCallback(async (appId: string, member: MemberRow, roles: string[]) => {
    try {
      const body = await apiFetch<{ roles: string[] }>(
        `/api/v1/admin/apps/${appId}/members/${member.app_user_id}`,
        {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ roles }),
        },
      );
      setMembers((prev) =>
        prev.map((m) => (m.app_user_id === member.app_user_id ? { ...m, roles: body.roles ?? [] } : m)),
      );
      toast.success(`已更新 ${member.display_name || member.email} 的角色（实时生效）`);
    } catch (err) {
      toast.error(toastError(err, '更新角色失败'));
    }
  }, []);

  const openDetail = useCallback(async (app: AppItem) => {
    setDetail({ app, manifest: null });
    setDetailSection('access');
    setDetailLoading(true);
    setAccessMode('all');
    setAccessUsers([]);
    setUserQuery('');
    setUserResults([]);
    try {
      // 生效 manifest 从 plan 接口旁路拿不到（它只回候选版），直接复用 list 里的
      // has_manifest 标记 + 详情接口（后端无单独生效 manifest 端点 → 用 plan 404 兜底）
      const [body, access] = await Promise.all([
        apiFetch<{ manifest?: Record<string, unknown> } | null>(
          `/api/v1/admin/apps/${app.id}/plan`,
        ).catch(() => null),
        apiFetch<{ mode: 'all' | 'allowlist'; users: AccessUser[] }>(
          `/api/v1/admin/apps/${app.id}/access`,
        ).catch(() => null),
      ]);
      setDetail({ app, manifest: body?.manifest ?? null });
      if (access) {
        setAccessMode(access.mode === 'allowlist' ? 'allowlist' : 'all');
        setAccessUsers(access.users ?? []);
      }
      // 管理页数据源：成员 / 审计 / 数据浏览（第一个模型）
      setMgmtLoading(true);
      const [memberBody, auditBody] = await Promise.all([
        apiFetch<{ items: MemberRow[] }>(`/api/v1/admin/apps/${app.id}/members`).catch(() => null),
        apiFetch<{ items: AuditRow[] }>(`/api/v1/admin/apps/${app.id}/audit?limit=50`).catch(() => null),
      ]);
      setMembers(memberBody?.items ?? []);
      setAuditRows(auditBody?.items ?? []);
      const models = ((body?.manifest as { models?: Array<{ name?: string }> })?.models ?? [])
        .map((m) => m?.name)
        .filter((n): n is string => Boolean(n));
      const first = models[0] ?? '';
      setRecordsModel(first);
      setRecords(null);
      if (first) {
        void loadRecords(app.id, first, 'prod');
      }
      setMgmtLoading(false);
    } finally {
      setDetailLoading(false);
    }
  }, []);

  const searchPlatformUsers = useCallback(async (q: string) => {
    setUserQuery(q);
    if (!can('user:view')) {
      // 无权查询用户时不发请求：避免静默 403，UI 在下方给出明确提示
      setUserResults([]);
      return;
    }
    try {
      const body = await listUsers({ search: q, offset: 0, limit: 20 });
      setUserResults(body.items.map((u) => ({ id: u.id, email: u.email, name: u.name })));
    } catch {
      setUserResults([]);
    }
  }, [can]);

  const saveAccess = useCallback(async (appId: string) => {
    setAccessSaving(true);
    try {
      const body = await apiFetch<{ mode: 'all' | 'allowlist'; users: AccessUser[] }>(
        `/api/v1/admin/apps/${appId}/access`,
        {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            mode: accessMode,
            user_ids: accessMode === 'allowlist' ? accessUsers.map((u) => u.id) : [],
          }),
        },
      );
      setAccessMode(body.mode);
      setAccessUsers(body.users ?? []);
      toast.success(accessMode === 'allowlist' ? '已更新白名单（立即生效）' : '已对全部平台用户开放');
    } catch (err) {
      toast.error(toastError(err, '保存访问控制失败'));
    } finally {
      setAccessSaving(false);
    }
  }, [accessMode, accessUsers]);

  const cardBase =
    'rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-1)] p-4 shadow-sm';
  const chipBase = 'rounded-full px-2.5 py-1 text-[11px] font-semibold';

  const riskCount = useMemo(
    () => (reviewing ? reviewing.plan.filter((p) => p.risk || p.op === '!').length : 0),
    [reviewing],
  );

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-[var(--foreground)]">网站应用</h1>
          <p className="mt-1 text-sm text-[var(--muted-foreground)]">
            生成的网站升级为「有登录、有数据、有权限」的应用——manifest 声明 + plan 审批
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => void load()}
            className="inline-flex items-center gap-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-1)] px-3 py-2 text-sm font-medium text-[var(--foreground)] transition-colors hover:bg-[var(--surface-2)]"
          >
            <RefreshCw size={15} className={loading ? 'animate-spin' : ''} />
            刷新
          </button>
          <button
            type="button"
            onClick={() => setShowCreate(true)}
            className="inline-flex items-center gap-1.5 rounded-lg bg-[var(--primary)] px-3.5 py-2 text-sm font-semibold text-[var(--primary-foreground)] transition-colors hover:bg-[var(--primary)]/90 active:scale-[0.98]"
          >
            <Plus size={15} /> 新建应用
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-xl border border-rose-300/60 bg-rose-50/80 px-4 py-3 text-sm text-rose-700 dark:border-rose-500/40 dark:bg-rose-500/10 dark:text-rose-300">
          {error}
        </div>
      )}

      {loading && !apps && (
        <div className="h-40 animate-pulse rounded-xl bg-[var(--surface-2)]" aria-busy="true" />
      )}

      {/* 应用列表 */}
      {apps && (
        <div className={cardBase}>
          {apps.length === 0 ? (
            <div className="flex min-h-[280px] flex-col items-center justify-center gap-3 text-sm text-[var(--muted-foreground)]">
              <FileCode size={32} className="opacity-40" />
              <p>还没有应用</p>
              <p className="max-w-md text-center text-xs opacity-70">
                「新建应用」生成 slug 与 secret，之后用 AI 从业务描述生成 manifest，
                经 plan 审批后即可让生成的网站读写数据
              </p>
            </div>
          ) : (
            <ul className="divide-y divide-[var(--border-subtle)]/60">
              {apps.map((a) => (
                <li key={a.id} className="flex flex-wrap items-center gap-3 py-3 first:pt-0 last:pb-0">
                  <div className="min-w-0 flex-1">
                    <p className="flex items-center gap-2 font-medium text-[var(--foreground)]">
                      {a.name}
                      <span className="font-mono text-xs text-[var(--muted-foreground)]">{a.slug}</span>
                      {a.has_pending_manifest && (
                        <span className={`${chipBase} bg-amber-50 text-amber-700 dark:bg-amber-500/10 dark:text-amber-300`}>
                          待审批
                        </span>
                      )}
                    </p>
                    <p className="mt-0.5 text-[11px] text-[var(--muted-foreground)]">
                      状态 {statusLabel(a.status)} · 创建于 {timeOf(a.created_at)}
                    </p>
                  </div>
                  <div className="flex flex-shrink-0 items-center gap-2">
                    {a.has_pending_manifest && (
                      <button
                        type="button"
                        onClick={() => void openReview(a)}
                        className="inline-flex items-center gap-1 rounded-full bg-amber-500 px-3 py-1.5 text-[11px] font-semibold text-white transition-colors hover:bg-amber-600 active:scale-95"
                      >
                        <ShieldAlert size={12} /> 审批变更
                      </button>
                    )}
                    {a.has_manifest && (
                      <button
                        type="button"
                        onClick={() => void openDetail(a)}
                        className="inline-flex items-center gap-1 rounded-full border border-[var(--border-subtle)] px-3 py-1.5 text-[11px] font-semibold text-[var(--foreground)] transition-colors hover:bg-[var(--surface-2)] active:scale-95"
                      >
                        <FileCode size={12} /> 生效版本
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => openEditor(a)}
                      className="inline-flex items-center gap-1 rounded-full border border-[var(--border-subtle)] px-3 py-1.5 text-[11px] font-semibold text-[var(--foreground)] transition-colors hover:bg-[var(--surface-2)] active:scale-95"
                    >
                      <Pencil size={12} /> {a.has_manifest ? '提交新版本' : '编写 manifest'}
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {/* 新建应用 */}
      {showCreate && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" role="dialog" aria-label="新建应用" onClick={() => setShowCreate(false)}>
          <div className="w-full max-w-md rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-1)] p-5 shadow-xl" onClick={(e) => e.stopPropagation()}>
            <h2 className="mb-3 text-base font-bold text-[var(--foreground)]">新建应用</h2>
            <label className="block text-xs font-medium text-[var(--muted-foreground)]">名称</label>
            <input
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
              placeholder="例如：客户反馈看板"
              className="mt-1 w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-0)] px-3 py-2 text-sm text-[var(--foreground)]"
            />
            <label className="mt-3 block text-xs font-medium text-[var(--muted-foreground)]">slug（数据端点路径标识）</label>
            <input
              value={newSlug}
              onChange={(e) => setNewSlug(e.target.value.toLowerCase())}
              placeholder="feedback-board"
              className="mt-1 w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-0)] px-3 py-2 font-mono text-sm text-[var(--foreground)]"
            />
            <div className="mt-4 flex justify-end gap-2">
              <button type="button" onClick={() => setShowCreate(false)} className="rounded-lg px-3 py-2 text-sm text-[var(--muted-foreground)] hover:text-[var(--foreground)]">
                取消
              </button>
              <button
                type="button"
                onClick={() => void createApp()}
                disabled={creating}
                className="inline-flex items-center gap-1.5 rounded-lg bg-[var(--primary)] px-4 py-2 text-sm font-semibold text-[var(--primary-foreground)] active:scale-[0.98] disabled:opacity-60"
              >
                {creating && <Loader2 size={14} className="animate-spin" />} 创建
              </button>
            </div>
          </div>
        </div>
      )}

      {/* secret 仅本次返回 */}
      {createdSecret && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" role="dialog" aria-label="应用密钥">
          <div className="w-full max-w-lg rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-1)] p-5 shadow-xl">
            <h2 className="mb-1 text-base font-bold text-[var(--foreground)]">「{createdSecret.name}」已创建</h2>
            <p className="mb-3 flex items-center gap-1 text-xs text-rose-600 dark:text-rose-400">
              <ShieldAlert size={13} /> secret 仅本次显示，关闭后无法再取（请立即复制保存）
            </p>
            <div className="flex items-center gap-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-2)] px-3 py-2.5">
              <code className="min-w-0 flex-1 truncate font-mono text-xs text-[var(--foreground)]">{createdSecret.secret}</code>
              <button
                type="button"
                onClick={() => {
                  void copyText(createdSecret.secret).then((ok) => toast[ok ? 'success' : 'error'](ok ? '已复制' : '复制失败'));
                }}
                className="flex-shrink-0 rounded-md p-1.5 text-[var(--muted-foreground)] hover:bg-[var(--surface-3)] hover:text-[var(--foreground)]"
                aria-label="复制 secret"
              >
                <Copy size={14} />
              </button>
            </div>
            <div className="mt-4 flex justify-end">
              <button
                type="button"
                onClick={() => {
                  setCreatedSecret(null);
                  const app = apps?.find((x) => x.slug === createdSecret.slug);
                  if (app) openEditor(app);
                }}
                className="rounded-lg bg-[var(--primary)] px-4 py-2 text-sm font-semibold text-[var(--primary-foreground)] active:scale-[0.98]"
              >
                已保存，继续编写 manifest
              </button>
            </div>
          </div>
        </div>
      )}

      {/* manifest 编辑器（AI 草稿 + 手工微调） */}
      {editing && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" role="dialog" aria-label="编辑 manifest" onClick={() => setEditing(null)}>
          <div className="flex max-h-[88vh] w-full max-w-3xl flex-col rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-1)] p-5 shadow-xl" onClick={(e) => e.stopPropagation()}>
            <h2 className="text-base font-bold text-[var(--foreground)]">
              {editing.app.has_manifest ? '提交新版本 manifest' : '编写 manifest'} · {editing.app.name}
            </h2>
            <p className="mt-1 text-xs text-[var(--muted-foreground)]">
              建议流程：写一句业务描述 → AI 起草 → 手工微调 → 提交（生成 plan 待审批）
            </p>

            <label className="mt-3 block text-xs font-medium text-[var(--muted-foreground)]">
              业务描述（AI 起草用：「收集客户反馈，作者能改自己的，管理员能删」）
            </label>
            <div className="mt-1 flex gap-2">
              <input
                value={editing.brief}
                onChange={(e) => setEditing((prev) => (prev ? { ...prev, brief: e.target.value } : prev))}
                placeholder="一句话说清这个应用是给谁、干什么用的…"
                className="min-w-0 flex-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-0)] px-3 py-2 text-sm text-[var(--foreground)]"
              />
              <button
                type="button"
                onClick={() => void aiDraft()}
                disabled={editing.aiLoading}
                className="inline-flex flex-shrink-0 items-center gap-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-2)] px-3.5 py-2 text-sm font-semibold text-[var(--foreground)] transition-colors hover:bg-[var(--surface-3)] active:scale-[0.98] disabled:opacity-60"
              >
                {editing.aiLoading ? <Loader2 size={14} className="animate-spin" /> : <Sparkles size={14} />}
                {editing.aiLoading ? '生成中…' : 'AI 起草'}
              </button>
            </div>

            <label className="mt-3 block text-xs font-medium text-[var(--muted-foreground)]">manifest JSON</label>
            <textarea
              value={editing.manifestText}
              onChange={(e) => setEditing((prev) => (prev ? { ...prev, manifestText: e.target.value } : prev))}
              rows={16}
              spellCheck={false}
              placeholder='点击「AI 起草」从业务描述生成，或直接粘贴 manifest…'
              className="mt-1 w-full flex-1 resize-y rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-0)] px-3 py-2.5 font-mono text-xs leading-relaxed text-[var(--foreground)]"
              aria-label="manifest JSON"
            />

            <div className="mt-3 flex justify-end gap-2">
              <button type="button" onClick={() => setEditing(null)} className="rounded-lg px-3 py-2 text-sm text-[var(--muted-foreground)] hover:text-[var(--foreground)]">
                取消
              </button>
              <button
                type="button"
                onClick={() => void submitManifest(editing.app, editing.manifestText)}
                className="rounded-lg bg-[var(--primary)] px-4 py-2 text-sm font-semibold text-[var(--primary-foreground)] active:scale-[0.98]"
              >
                提交（生成变更计划）
              </button>
            </div>
          </div>
        </div>
      )}

      {/* plan 审批 */}
      {reviewing && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" role="dialog" aria-label="审批变更计划" onClick={() => setReviewing(null)}>
          <div className="flex max-h-[88vh] w-full max-w-2xl flex-col rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-1)] p-5 shadow-xl" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-center justify-between">
              <h2 className="text-base font-bold text-[var(--foreground)]">变更计划 · {reviewing.app.name}</h2>
              {riskCount > 0 && (
                <span className={`${chipBase} bg-rose-50 text-rose-700 dark:bg-rose-500/10 dark:text-rose-300`}>
                  {riskCount} 项风险
                </span>
              )}
            </div>
            <p className="mt-1 text-xs text-[var(--muted-foreground)]">
              「申请什么 ≠ 批什么」：可逐项收紧（取消勾选的项回退旧值），批准即生效并落审计。
            </p>

            <div className="mt-3 flex items-center gap-3 text-xs">
              <label className="inline-flex items-center gap-1.5 font-medium text-[var(--foreground)]">
                <input
                  type="radio"
                  checked={approvedPaths === null}
                  onChange={() => setApprovedPaths(null)}
                />
                全部批准
              </label>
              <label className="inline-flex items-center gap-1.5 text-[var(--muted-foreground)]">
                <input
                  type="radio"
                  checked={approvedPaths !== null}
                  onChange={() => {
                    // 逐项收紧：默认只勾选非风险项（风险项必须显式点头）
                    setApprovedPaths(
                      new Set(reviewing.plan.filter((p) => !p.risk && p.op !== '!').map((p) => p.path)),
                    );
                  }}
                />
                逐项收紧
              </label>
            </div>

            <ul className="mt-2 min-h-0 flex-1 space-y-1.5 overflow-y-auto">
              {reviewing.plan.map((p) => {
                const meta = OP_LABEL[p.op] ?? OP_LABEL['='];
                const isRisk = p.risk || p.op === '!';
                const checked = approvedPaths === null ? true : approvedPaths.has(p.path);
                return (
                  <li
                    key={p.path}
                    className={`flex items-start gap-2 rounded-lg border px-3 py-2 text-xs ${
                      isRisk
                        ? 'border-rose-200 bg-rose-50/60 dark:border-rose-500/30 dark:bg-rose-500/5'
                        : 'border-[var(--border-subtle)] bg-[var(--surface-2)]'
                    }`}
                  >
                    {approvedPaths !== null ? (
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={(e) => {
                          setApprovedPaths((prev) => {
                            const next = new Set(prev ?? []);
                            if (e.target.checked) next.add(p.path);
                            else next.delete(p.path);
                            return next;
                          });
                        }}
                        className="mt-0.5"
                        aria-label={`批准 ${p.path}`}
                      />
                    ) : (
                      <span className={`${chipBase} ${meta.cls} flex-shrink-0`}>{meta.label}</span>
                    )}
                    <div className="min-w-0">
                      <p className="font-mono text-[var(--foreground)]">{p.path}</p>
                      <p className="mt-0.5 text-[var(--muted-foreground)]">{p.detail}</p>
                    </div>
                  </li>
                );
              })}
            </ul>

            <div className="mt-3 flex justify-end gap-2">
              <button
                type="button"
                onClick={() => void decide(reviewing.app, false)}
                disabled={deciding}
                className="inline-flex items-center gap-1.5 rounded-lg border border-rose-200 px-4 py-2 text-sm font-semibold text-rose-600 transition-colors hover:bg-rose-50 dark:border-rose-500/40 dark:hover:bg-rose-500/15 disabled:opacity-60"
              >
                <X size={14} /> 拒绝
              </button>
              <button
                type="button"
                onClick={() => void decide(reviewing.app, true)}
                disabled={deciding || (approvedPaths !== null && approvedPaths.size === 0 && riskCount > 0)}
                className="inline-flex items-center gap-1.5 rounded-lg bg-[var(--primary)] px-4 py-2 text-sm font-semibold text-[var(--primary-foreground)] active:scale-[0.98] disabled:opacity-60"
              >
                {deciding ? <Loader2 size={14} className="animate-spin" /> : <Check size={14} />}
                {approvedPaths === null ? '全部批准并生效' : `批准 ${approvedPaths?.size ?? 0} 项并生效`}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* 详情（生效版本 + SDK 接入说明）：左侧章节导航 + 右侧内容 */}
      {detail && (() => {
        const declared: string[] = ((detail.manifest as { auth?: { roles?: string[] } })?.auth?.roles) ?? ['viewer', 'editor', 'admin'];
        const models = ((detail.manifest as { models?: Array<{ name?: string }> })?.models ?? [])
          .map((m) => m?.name)
          .filter((n): n is string => Boolean(n));
        const SECTIONS = [
          { id: 'access' as const, label: '访问控制', desc: '谁能进入本应用', icon: Shield },
          { id: 'members' as const, label: '成员与角色', desc: `${members.length} 位成员`, icon: Users },
          { id: 'data' as const, label: '数据浏览', desc: '管理端只读查看应用数据', icon: Database },
          { id: 'audit' as const, label: '审计日志', desc: `${auditRows.length} 条记录`, icon: ScrollText },
          { id: 'sdk' as const, label: '接入说明', desc: '复制给建站用户', icon: BookOpen },
          { id: 'manifest' as const, label: '生效 manifest', desc: '当前线上配置', icon: FileCode },
        ];
        const SectionIcon = SECTIONS.find((s) => s.id === detailSection)?.icon ?? Shield;
        const sectionMeta = SECTIONS.find((s) => s.id === detailSection)!;
        const panelCls = 'rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-1)]';
        const emptyCls = 'flex flex-col items-center justify-center gap-2 rounded-xl border border-dashed border-[var(--border-medium)] bg-[var(--surface-0)]/40 px-4 py-10 text-center';

        return createPortal(
        <div className="fixed inset-0 z-[100] flex items-center justify-center bg-black/50 p-4 backdrop-blur-sm" role="dialog" aria-label="应用详情" onClick={() => setDetail(null)}>
          <div
            className="flex max-h-[92vh] w-full max-w-5xl flex-col overflow-hidden rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface-1)] shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            {/* 头部 */}
            <div className="flex items-start justify-between gap-4 border-b border-[var(--border-subtle)] bg-[var(--surface-2)]/50 px-6 py-4">
              <div className="flex min-w-0 items-center gap-3">
                <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-[var(--primary)] text-[var(--primary-foreground)] shadow-sm">
                  <KeyRound size={20} />
                </div>
                <div className="min-w-0">
                  <h2 className="truncate text-base font-bold text-[var(--foreground)]">应用管理 · {detail.app.name}</h2>
                  <p className="mt-0.5 flex items-center gap-2 text-[11px] text-[var(--muted-foreground)]">
                    <span className="font-mono">{detail.app.slug}</span>
                    <span className="text-[var(--border-strong)]">·</span>
                    <span>状态 {statusLabel(detail.app.status)}</span>
                    <span className="text-[var(--border-strong)]">·</span>
                    <span>所有修改即时生效并留痕</span>
                  </p>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setDetail(null)}
                className="shrink-0 rounded-lg p-2 text-[var(--muted-foreground)] transition-colors hover:bg-[var(--surface-3)] hover:text-[var(--foreground)]"
                aria-label="关闭详情"
              >
                <X size={18} />
              </button>
            </div>

            {detailLoading ? (
              <div className="flex h-64 items-center justify-center" aria-busy="true">
                <Loader2 size={22} className="animate-spin text-[var(--muted-foreground)]" />
              </div>
            ) : (
              <div className="flex min-h-0 flex-1">
                {/* 左侧章节导航 */}
                <nav className="hidden w-56 shrink-0 flex-col gap-1 border-r border-[var(--border-subtle)] bg-[var(--surface-0)]/40 p-3 sm:flex" aria-label="应用管理章节">
                  {SECTIONS.map((sec) => {
                    const Icon = sec.icon;
                    const active = detailSection === sec.id;
                    return (
                      <button
                        key={sec.id}
                        type="button"
                        onClick={() => setDetailSection(sec.id)}
                        className={
                          active
                            ? 'flex items-center gap-2.5 rounded-lg bg-[var(--accent)] px-3 py-2 text-left text-xs font-semibold text-[var(--accent-foreground)]'
                            : 'flex items-center gap-2.5 rounded-lg px-3 py-2 text-left text-xs font-medium text-[var(--muted-foreground)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--foreground)]'
                        }
                      >
                        <Icon size={15} className="shrink-0" />
                        <span className="truncate">{sec.label}</span>
                      </button>
                    );
                  })}
                </nav>

                {/* 右侧内容 */}
                <div className="flex min-h-0 flex-1 flex-col">
                  {/* 移动端章节切换（窄屏没有左侧导航） */}
                  <div className="flex gap-1.5 overflow-x-auto border-b border-[var(--border-subtle)] p-3 sm:hidden">
                    {SECTIONS.map((sec) => (
                      <button
                        key={sec.id}
                        type="button"
                        onClick={() => setDetailSection(sec.id)}
                        className={
                          detailSection === sec.id
                            ? 'shrink-0 rounded-full bg-[var(--primary)] px-3 py-1 text-[11px] font-semibold text-[var(--primary-foreground)]'
                            : 'shrink-0 rounded-full border border-[var(--border-subtle)] px-3 py-1 text-[11px] text-[var(--muted-foreground)]'
                        }
                      >
                        {sec.label}
                      </button>
                    ))}
                  </div>

                  <div className="min-h-0 flex-1 overflow-y-auto p-6">
                    {/* 章节标题 */}
                    <div className="mb-5 flex items-center gap-3">
                      <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-[var(--accent)] text-[var(--accent-foreground)]">
                        <SectionIcon size={17} />
                      </div>
                      <div>
                        <h3 className="text-sm font-bold text-[var(--foreground)]">{sectionMeta.label}</h3>
                        <p className="text-[11px] text-[var(--muted-foreground)]">{sectionMeta.desc}</p>
                      </div>
                    </div>

                    {/* 访问控制 */}
                    {detailSection === 'access' && (
                      <div className={panelCls + ' p-4'}>
                        <div className="flex flex-wrap items-center gap-4 text-xs text-[var(--foreground)]">
                          <label className="inline-flex items-center gap-2">
                            <input type="radio" name={`access-mode-${detail.app.id}`} checked={accessMode === 'all'} onChange={() => setAccessMode('all')} />
                            所有平台用户
                          </label>
                          <label className="inline-flex items-center gap-2">
                            <input type="radio" name={`access-mode-${detail.app.id}`} checked={accessMode === 'allowlist'} onChange={() => setAccessMode('allowlist')} />
                            仅白名单（指定成员）
                          </label>
                        </div>

                        {accessMode === 'allowlist' && (
                          <div className="mt-4 space-y-3">
                            <div className="flex flex-wrap gap-1.5">
                              {accessUsers.length === 0 ? (
                                <div className={emptyCls + ' w-full'}>
                                  <Users size={22} className="opacity-40" />
                                  <p className="text-xs text-[var(--muted-foreground)]">还没有成员——搜索并添加后，只有名单里的平台账号能进入本应用。</p>
                                </div>
                              ) : (
                                accessUsers.map((u) => (
                                  <span key={u.id} className="inline-flex items-center gap-1.5 rounded-full border border-[var(--border-subtle)] bg-[var(--surface-2)] px-2.5 py-1 text-xs text-[var(--foreground)]">
                                    <Users size={12} />
                                    {u.name || u.email}
                                    <button
                                      type="button"
                                      aria-label={`移除 ${u.email}`}
                                      onClick={() => setAccessUsers((prev) => prev.filter((x) => x.id !== u.id))}
                                      className="rounded p-0.5 text-[var(--muted-foreground)] hover:text-rose-500"
                                    >
                                      <X size={12} />
                                    </button>
                                  </span>
                                ))
                              )}
                            </div>
                            <div>
                              <input
                                type="text"
                                value={userQuery}
                                onChange={(e) => void searchPlatformUsers(e.target.value)}
                                placeholder={can('user:view') ? '搜索平台用户（邮箱 / 姓名）' : '无权搜索平台用户'}
                                disabled={!can('user:view')}
                                className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-0)] px-3 py-2 text-xs outline-none focus-visible:border-[var(--ring)] disabled:opacity-50"
                              />
                              {!can('user:view') && (
                                <p className="mt-1.5 text-[11px] text-[var(--muted-foreground)]">
                                  添加白名单成员需要「user:view」权限点（只读查看），请联系管理员授予（已有成员仍可移除）。
                                </p>
                              )}
                              {userQuery && userResults.length > 0 && (
                                <ul className="mt-1.5 max-h-40 overflow-y-auto rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-0)]">
                                  {userResults
                                    .filter((u) => !accessUsers.some((x) => x.id === u.id))
                                    .map((u) => (
                                      <li key={u.id}>
                                        <button
                                          type="button"
                                          onClick={() => setAccessUsers((prev) => [...prev, u])}
                                          className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-xs hover:bg-[var(--surface-2)]"
                                        >
                                          <span className="truncate">{[u.name, u.email].filter(Boolean).join(' · ')}</span>
                                          <Plus size={12} className="shrink-0 text-[var(--muted-foreground)]" />
                                        </button>
                                      </li>
                                    ))}
                                </ul>
                              )}
                            </div>
                          </div>
                        )}

                        <div className="mt-5 flex items-center justify-between gap-3 border-t border-[var(--border-subtle)] pt-4">
                          <p className="text-[11px] leading-relaxed text-[var(--muted-foreground)]">
                            白名单移除立即生效（已签发的应用令牌同请求即失效）。
                          </p>
                          <button
                            type="button"
                            onClick={() => void saveAccess(detail.app.id)}
                            disabled={accessSaving}
                            className="inline-flex shrink-0 items-center gap-1.5 rounded-lg bg-[var(--primary)] px-3.5 py-2 text-xs font-semibold text-[var(--primary-foreground)] transition-colors hover:opacity-90 disabled:opacity-60"
                          >
                            {accessSaving ? <Loader2 size={13} className="animate-spin" /> : <Check size={13} />}
                            保存访问控制
                          </button>
                        </div>
                      </div>
                    )}

                    {/* 成员与角色 */}
                    {detailSection === 'members' && (
                      <div className={panelCls + ' p-4'}>
                        {mgmtLoading ? (
                          <div className="flex h-24 items-center justify-center"><Loader2 size={16} className="animate-spin text-[var(--muted-foreground)]" /></div>
                        ) : members.length === 0 ? (
                          <div className={emptyCls}>
                            <Users size={22} className="opacity-40" />
                            <p className="text-xs text-[var(--muted-foreground)]">还没有成员登录过。学员用 AgenticOS 账号打开站点后会自动出现。</p>
                          </div>
                        ) : (
                          <ul className="divide-y divide-[var(--border-subtle)]">
                            {members.map((m) => (
                              <li key={m.app_user_id} className="flex flex-wrap items-center justify-between gap-3 py-3">
                                <div className="min-w-0">
                                  <p className="truncate text-xs font-semibold text-[var(--foreground)]">
                                    {m.display_name || m.email}
                                    {m.platform_user_id ? <span className="ml-1 text-[10px] font-normal text-[var(--muted-foreground)]">（平台 #{m.platform_user_id}）</span> : null}
                                  </p>
                                  <p className="truncate text-[11px] text-[var(--muted-foreground)]">{m.email}{m.platform_role ? ` · 平台角色 ${m.platform_role}` : ''}</p>
                                </div>
                                <div className="flex flex-wrap items-center gap-1.5">
                                  {declared.map((role) => {
                                    const active = m.roles.includes(role);
                                    return (
                                      <button
                                        key={role}
                                        type="button"
                                        onClick={() => {
                                          const next = active ? m.roles.filter((r) => r !== role) : [...m.roles, role];
                                          void updateMemberRoles(detail.app.id, m, next);
                                        }}
                                        className={
                                          active
                                            ? 'rounded-full bg-[var(--primary)] px-2.5 py-1 text-[10px] font-semibold text-[var(--primary-foreground)] transition-colors'
                                            : 'rounded-full border border-[var(--border-subtle)] px-2.5 py-1 text-[10px] text-[var(--muted-foreground)] transition-colors hover:text-[var(--foreground)]'
                                        }
                                      >
                                        {role}
                                      </button>
                                    );
                                  })}
                                </div>
                              </li>
                            ))}
                          </ul>
                        )}
                      </div>
                    )}

                    {/* 数据浏览 */}
                    {detailSection === 'data' && (
                      <div className={panelCls + ' p-4'}>
                        <div className="flex flex-wrap items-center gap-2">
                          <select
                            value={recordsModel}
                            onChange={(e) => {
                              const m = e.target.value;
                              setRecordsModel(m);
                              if (detail) void loadRecords(detail.app.id, m, recordsEnv);
                            }}
                            className="h-9 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-0)] px-3 text-xs"
                          >
                            {models.length === 0 && <option value="">无模型</option>}
                            {models.map((name) => <option key={name} value={name}>{name}</option>)}
                          </select>
                          <select
                            value={recordsEnv}
                            onChange={(e) => {
                              const env = e.target.value as 'prod' | 'dev';
                              setRecordsEnv(env);
                              if (detail && recordsModel) void loadRecords(detail.app.id, recordsModel, env);
                            }}
                            className="h-9 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-0)] px-3 text-xs"
                          >
                            <option value="prod">prod</option>
                            <option value="dev">dev</option>
                          </select>
                          {records && <span className="rounded-full bg-[var(--surface-2)] px-2.5 py-1 text-[11px] text-[var(--muted-foreground)]">共 {records.total} 条</span>}
                        </div>
                        <div className="mt-4">
                          {records && records.items.length > 0 ? (
                            <ul className="max-h-72 space-y-2 overflow-y-auto">
                              {records.items.map((r) => (
                                <li key={r.id} className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-0)] px-3 py-2.5">
                                  <div className="flex items-center justify-between gap-2 text-[10px] text-[var(--muted-foreground)]">
                                    <span className="truncate font-mono">{r.id.slice(0, 8)} · owner {r.owner_id ?? '—'}</span>
                                    <span>{r.updated_at ? new Date(r.updated_at).toLocaleString('zh-CN', { hour12: false }) : '—'}</span>
                                  </div>
                                  <pre className="mt-1.5 max-h-24 overflow-auto whitespace-pre-wrap break-all font-mono text-[11px] leading-relaxed text-[var(--foreground)]">{JSON.stringify(r.data)}</pre>
                                </li>
                              ))}
                            </ul>
                          ) : (
                            <div className={emptyCls}>
                              <Database size={22} className="opacity-40" />
                              <p className="text-xs text-[var(--muted-foreground)]">该模型暂无数据。</p>
                            </div>
                          )}
                        </div>
                      </div>
                    )}

                    {/* 审计 */}
                    {detailSection === 'audit' && (
                      <div className={panelCls + ' p-4'}>
                        {auditRows.length === 0 ? (
                          <div className={emptyCls}>
                            <ScrollText size={22} className="opacity-40" />
                            <p className="text-xs text-[var(--muted-foreground)]">暂无审计记录。</p>
                          </div>
                        ) : (
                          <ul className="max-h-80 divide-y divide-[var(--border-subtle)] overflow-y-auto">
                            {auditRows.map((row) => (
                              <li key={row.id} className="flex items-start justify-between gap-3 py-2.5 text-[11px]">
                                <div className="min-w-0">
                                  <p className="truncate font-mono text-[var(--foreground)]">
                                    {row.action}
                                    <span className={row.result === 'deny' ? 'ml-2 rounded-full bg-rose-50 px-1.5 py-0.5 text-[10px] font-semibold text-rose-600 dark:bg-rose-500/10 dark:text-rose-400' : 'ml-2 rounded-full bg-emerald-50 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-600 dark:bg-emerald-500/10 dark:text-emerald-400'}>
                                      {row.result}
                                    </span>
                                  </p>
                                  <p className="truncate text-[var(--muted-foreground)]">{row.actor_email ?? '—'}</p>
                                </div>
                                <span className="shrink-0 text-[var(--muted-foreground)]">
                                  {row.created_at ? new Date(row.created_at).toLocaleString('zh-CN', { hour12: false }) : '—'}
                                </span>
                              </li>
                            ))}
                          </ul>
                        )}
                      </div>
                    )}

                    {/* 接入说明 */}
                    {detailSection === 'sdk' && (
                      <div className={panelCls + ' p-4'}>
                        <div className="mb-4 flex items-start gap-3">
                          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-[var(--surface-2)] text-[var(--muted-foreground)]">
                            <BookOpen size={17} />
                          </div>
                          <p className="text-xs leading-relaxed text-[var(--muted-foreground)]">
                            把下面的接入说明复制转发给建站用户：页面里引入 SDK 脚本，用 AgenticOS 平台账号登录，
                            数据读写权限由平台判定，前端不需要写 if。
                          </p>
                        </div>
                        <button
                          type="button"
                          onClick={() => {
                            void copyText(sdkUsageMarkdown(detail.app)).then((ok) => toast[ok ? 'success' : 'error'](ok ? '接入说明已复制（Markdown）' : '复制失败'));
                          }}
                          className="inline-flex items-center gap-1.5 rounded-lg bg-[var(--primary)] px-3.5 py-2 text-xs font-semibold text-[var(--primary-foreground)] transition-colors hover:opacity-90"
                        >
                          <Copy size={13} /> 复制接入说明
                        </button>
                      </div>
                    )}

                    {/* 生效 manifest */}
                    {detailSection === 'manifest' && (
                      <div className={panelCls + ' overflow-hidden'}>
                        <pre className="max-h-[60vh] overflow-auto p-4 font-mono text-[11px] leading-relaxed text-[var(--muted-foreground)]">
                          {detail.manifest ? JSON.stringify(detail.manifest, null, 2) : '（读取失败或为空）'}
                        </pre>
                      </div>
                    )}
                  </div>
                </div>
              </div>
            )}
          </div>
        </div>
        , document.body);
      })()}
    </div>
  );
};
