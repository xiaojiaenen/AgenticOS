/**
 * 自建智能体：创建 / 编辑。
 *
 * 用户在这里定义一个专属助手：身份（名称/描述/头像）、能力边界（系统提示词）、
 * 可用模式（general/ppt/website/email/bigdata）、以及**可勾选的工具**——
 * 工具按模式分组，每个工具可单独开关，高风险工具可标记"需人工审批"。
 */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { motion } from 'motion/react';
import { getKnowledgeBases, createKnowledgeBase, uploadDocument, type KnowledgeBase } from '../services/knowledgeService';
import {
  ArrowLeft, BookOpen, Bot, Check, Library, Loader2, Plus,
  Plug, Save, ShieldAlert, Trash2, Wand2, Wrench,
} from 'lucide-react';
import { toast } from 'sonner';
import { toastError } from '../lib/errors';
import { Button } from '../components/shadcn/button';
import { Input } from '../components/shadcn/input';
import { Badge } from '../components/ui/Badge';
import { AGENT_ICON_CHOICES } from '../components/ui/AgentIcon';
import { FormSkeleton } from '../components/ui/Skeletons';
import { EmptyState } from '../components/ui/EmptyState';
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '../components/shadcn/alert-dialog';
import { cn } from '../lib/utils';
import {
  createAgentProfile,
  deleteAgentProfile,
  getAgentStore,
  getMyAgents,
  updateAgentProfile,
  type AgentProfile,
  type AgentProfileSkill,
  type AgentProfileTool,
} from '../services/agentProfileService';
import {
  getMcpServers,
  getProfileMcpServers,
  setProfileMcpServers,
  type MCPServer,
} from '../services/mcpService';
import type { ToolCatalogItem } from '../services/toolConfigService';
import { useGoBack } from '../hooks/useGoBack';
import { TOOL_CATEGORIES, categoryOf } from '../lib/toolCategories';
import { hasCapability } from '@/services/authTokenStore';

/**
 * 工具分组由 lib/toolCategories.ts 统一维护（AgentEditor 与
 * AgentToolsPanel 共用同一份）—— 各写一份必然漂移：新增工具只在一处
 * 登记，另一处就落到「其他」。
 */
/**
 * 工具分类：`TOOL_CATEGORIES` 与 `categoryOf` 都从 lib/toolCategories.ts
 * 引入（与 AgentToolsPanel 共用，避免各写一份导致漂移）。
 */

const MODE_OPTIONS: { value: AgentProfile['response_mode']; label: string; hint: string }[] = [
  { value: 'general', label: '通用问答', hint: '日常问答、资料整理、轻量工具调用' },
  { value: 'ppt', label: '演示文稿', hint: '生成可编辑的 SVG 幻灯片并导出 PPTX' },
  { value: 'website', label: '网站生成', hint: '构建前端项目并预览/部署' },
  { value: 'email', label: '邮件助手', hint: '收发、搜索、统计邮件' },
  { value: 'bigdata', label: '大数据运维', hint: '巡检、排查、容量与应急止血' },
  { value: 'office', label: '办公文档', hint: '电子表格（公式/多工作表）+ 文档（标题层级/正文）' },
];

type EditorSection = 'basic' | 'prompt' | 'tool' | 'skill' | 'knowledge' | 'mcp';

/** 左侧分区导航：每项带当前值摘要，避免打开页面要通读全文 */
const SECTION_META: {
  key: EditorSection;
  label: string;
  hint: string;
  icon: React.ComponentType<{ size?: number; className?: string }>;
}[] = [
  { key: 'basic', label: '基本信息', hint: '名称、模式与可见范围', icon: Bot },
  { key: 'prompt', label: '提示词', hint: '定义它的行为方式', icon: Wand2 },
  { key: 'tool', label: '工具', hint: '能做什么', icon: Wrench },
  { key: 'skill', label: '技能', hint: '按什么流程做事', icon: BookOpen },
  { key: 'knowledge', label: '知识库', hint: '能查哪些资料', icon: Library },
  { key: 'mcp', label: 'MCP', hint: '能连哪些外部系统', icon: Plug },
];

/** 图标选项：与全站统一（kubai 插画图标），支持搜索。 */
const AVATAR_CHOICES = AGENT_ICON_CHOICES;

export const AgentEditor: React.FC = () => {
  const navigate = useNavigate();
  const { profileId } = useParams();
  const [searchParams] = useSearchParams();
  const editingId = profileId ? Number(profileId) : null;
  const isEditing = editingId !== null && Number.isFinite(editingId);

  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [systemPrompt, setSystemPrompt] = useState('');
  const [responseMode, setResponseMode] = useState<AgentProfile['response_mode']>(
    (searchParams.get('mode') as AgentProfile['response_mode']) || 'general',
  );
  const [avatar, setAvatar] = useState('sparkles');
  const [iconSearch, setIconSearch] = useState('');
  // 知识库白名单（空=不限制）；列表由 GET /knowledge/bases 按当前用户可见性过滤
  const [selectedKbIds, setSelectedKbIds] = useState<number[]>([]);
  const [kbList, setKbList] = useState<KnowledgeBase[]>([]);
  const [kbLoading, setKbLoading] = useState(false);
  const [kbSearch, setKbSearch] = useState('');
  const [newKbName, setNewKbName] = useState('');
  const [uploadingKbId, setUploadingKbId] = useState<number | null>(null);
  const [visibility, setVisibility] = useState<'private' | 'public'>('private');
  // 是否上架到智能体商店（= 其他人在商店里看得到这个智能体）。
  // 与 audienceMode 是两个概念：listed 决定「商店里有没有」，audience 决定
  // 「上架后谁能用」。用户自建的默认不上架（平台级动作，需审核），
  // 管理员可以直接勾。
  const [listed, setListed] = useState(false);
  // 上架是平台级动作，后端用 is_admin_like（user:manage）判定，前端必须同口径。
  const isAdminViewer = hasCapability('user:manage');
  // 启用范围：all = 全体用户；selected = 仅指定用户；none = 暂不开放给任何人。
  // 用户自建的智能体默认「暂不开放」—— 公开上架属于平台级动作，不该由
  // 自建者一键完成（审核成本与滥用风险都高）。
  const [audienceMode, setAudienceMode] = useState<'all' | 'selected' | 'none'>('none');
  // 仅当用户主动改动启用范围时才提交，避免编辑名字时把管理员配好的 ACL 清空
  const audienceTouchedRef = React.useRef(false);
  const [maxSteps, setMaxSteps] = useState<string>('');
  const [tab, setTab] = useState<EditorSection>('basic');

  /** 左侧导航的当前值摘要：不展开也能知道配了什么 */
  const sectionSummary = (key: EditorSection): string => {
    switch (key) {
      case 'basic':
        return name.trim() || '未命名';
      case 'prompt':
        return systemPrompt.trim() ? `${systemPrompt.trim().length} 字` : '未填写';
      case 'tool':
        return enabledCount > 0 ? `${enabledCount} 个已启用` : '未选择';
      case 'skill':
        return selectedSkills.length > 0 ? `${selectedSkills.length} 个技能` : '未绑定';
      case 'knowledge':
        return enabledTools.knowledge ? '检索已开启' : '未开启检索';
      case 'mcp':
        return grantedMcpServers.length > 0
          ? `${grantedMcpServers.length} 个服务`
          : '未授权';
    }
  };

  const sectionCount = (key: EditorSection): string => {
    switch (key) {
      case 'tool':
        return `${enabledCount}/${catalog.length}`;
      case 'skill':
        return selectedSkills.length > 0 ? String(selectedSkills.length) : '';
      default:
        return '';
    }
  };
  const [skills, setSkills] = useState<AgentProfileSkill[]>([]);
  const [selectedSkills, setSelectedSkills] = useState<number[]>([]);
  const [enabledTools, setEnabledTools] = useState<Record<string, boolean>>({});
  const [approvalTools, setApprovalTools] = useState<Record<string, boolean>>({});
  // 管理员在后台配的子工具审批粒度。此编辑器不提供 UI，但保存时必须原样回传 ——
  // 此前 buildToolsPayload 硬编码 `approval_sub_tools: []`，所有者只要改个名字
  // 保存，就把管理员配好的子工具审批静默清空（回到"全部子工具都要审批"）。
  const [approvalSubTools, setApprovalSubTools] = useState<Record<string, string[]>>({});
  const [catalog, setCatalog] = useState<ToolCatalogItem[]>([]);
  /** MCP 服务器列表 + 该智能体显式授权的服务器名集合 */
  const [mcpServers, setMcpServers] = useState<MCPServer[]>([]);
  const [grantedMcpServers, setGrantedMcpServers] = useState<string[]>([]);
  const [loading, setLoading] = useState(isEditing);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [leaveOpen, setLeaveOpen] = useState(false);
  const redirectTimerRef = useRef<number | null>(null);

  // 离开保护：与初始快照比较，未保存修改时先确认
  const initialSnapshotRef = useRef<string>('');
  const currentSnapshot = () =>
    JSON.stringify({
      name,
      description,
      systemPrompt,
      responseMode,
      avatar,
      visibility,
      listed,
      audienceMode,
      maxSteps,
      enabledTools,
      approvalTools,
      grantedMcpServers,
      selectedSkills,
      selectedKbIds,
    });
  const dirty = currentSnapshot() !== initialSnapshotRef.current;

  // 卸载时清理未执行的跳转定时器，避免组件已卸载后调用 navigate
  useEffect(
    () => () => {
      if (redirectTimerRef.current !== null) window.clearTimeout(redirectTimerRef.current);
    },
    [],
  );

  // 加载当前用户可见的知识库（自己的 + 公开/授权的）
  useEffect(() => {
    let alive = true;
    setKbLoading(true);
    getKnowledgeBases()
      .then((list) => { if (alive) setKbList(Array.isArray(list) ? list : []); })
      .catch(() => { if (alive) setKbList([]); })
      .finally(() => { if (alive) setKbLoading(false); });
    return () => { alive = false; };
  }, []);

  // 加载完成（或新建页首次就绪）后记录基线快照；此前不算"已修改"
  useEffect(() => {
    if (!loading) {
      initialSnapshotRef.current = currentSnapshot();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loading]);

  const backtrack = useGoBack('/agents');
  const goBack = () => {
    if (dirty) {
      setLeaveOpen(true);
      return;
    }
    // 有来路就回退（例如从商店点进来），否则回商店
    backtrack();
  };

  // 加载工具目录（编辑时还要回填已有配置）
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const store = await getAgentStore();
        if (cancelled) return;
        setCatalog(store.catalog ?? []);
        setSkills(store.available_skills ?? []);
        if (!isEditing) return;
        const mine = await getMyAgents();
        const profile = mine.items.find((item) => item.id === editingId);
        if (profile) applyProfile(profile);
        else {
          // 找不到时绝不保持空表单并禁用保存，避免覆盖错误
          const msg = '无法加载该智能体：可能不存在、已停用或你没有编辑权限。';
          setLoadError(msg);
          setError(msg);
        }
      } catch (err) {
        if (!cancelled) {
          const msg = err instanceof Error ? err.message : '加载失败';
          setLoadError(msg);
          setError(msg);
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [editingId]);

  // 加载 MCP 服务器列表 + 本智能体的授权
  //
  // MCP 授权走**独立端点**（/admin/mcp/profiles/{id}/servers），不复用
  // profile 的 external_systems 字段 —— 那套是「集成」，MCP 是「插件服务」，
  // 两者授权粒度不同（前者按 system_id，后者按 server_name）。
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const resp = await getMcpServers();
        if (cancelled) return;
        setMcpServers(resp.items ?? []);
        if (!isEditing || !editingId) return;
        const granted = await getProfileMcpServers(editingId);
        if (cancelled) return;
        setGrantedMcpServers(
          (granted.items ?? []).filter((i) => i.enabled).map((i) => i.server_name),
        );
      } catch {
        // 非管理员无权读取 MCP 列表时静默降级：不显示这个区块，不影响保存
        if (!cancelled) setMcpServers([]);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [editingId, isEditing]);

  const toggleMcpServer = (name: string) => {
    setGrantedMcpServers((prev) =>
      prev.includes(name) ? prev.filter((n) => n !== name) : [...prev, name],
    );
  };

  const applyProfile = (profile: AgentProfile) => {
    setName(profile.name);
    setDescription(profile.description || '');
    setSystemPrompt(profile.system_prompt || '');
    setResponseMode(profile.response_mode);
    setAvatar(profile.avatar || 'sparkles');
    setVisibility(profile.visibility || 'private');
    setListed(Boolean(profile.listed));
    setAudienceMode(
      (profile.audience_mode as 'all' | 'selected' | 'none' | undefined) || 'none',
    );
    audienceTouchedRef.current = false;
    setMaxSteps(profile.max_steps ? String(profile.max_steps) : '');
    const tools: Record<string, boolean> = {};
    const approvals: Record<string, boolean> = {};
    const subTools: Record<string, string[]> = {};
    for (const tool of profile.tools ?? []) {
      if (tool.enabled) tools[tool.tool_name] = true;
      if (tool.requires_approval) approvals[tool.tool_name] = true;
      if (tool.approval_sub_tools?.length) subTools[tool.tool_name] = tool.approval_sub_tools;
    }
    setEnabledTools(tools);
    setApprovalTools(approvals);
    setApprovalSubTools(subTools);
    setSelectedSkills((profile.skills ?? []).filter((s) => s.enabled).map((s) => s.id));
    setSelectedKbIds(profile.knowledge_base_ids ?? []);
  };

  // 切换模式不做隐式工具推荐：工具配置始终由用户显式勾选，避免"看不见的默认值"
  const toggleMode = (mode: AgentProfile['response_mode']) => setResponseMode(mode);

  const toggleTool = (toolName: string) => {
    setEnabledTools((prev) => ({ ...prev, [toolName]: !prev[toolName] }));
  };

  const toggleApproval = (toolName: string) => {
    setApprovalTools((prev) => ({ ...prev, [toolName]: !prev[toolName] }));
  };

  const grouped = useMemo(() => {
    const map = new Map<string, ToolCatalogItem[]>();
    for (const item of catalog) {
      const category = categoryOf(item.name);
      const bucket = map.get(category) ?? [];
      bucket.push(item);
      map.set(category, bucket);
    }
    // 按 TOOL_CATEGORIES 的声明顺序排列，"其他"永远垫底
    const order = [...Object.keys(TOOL_CATEGORIES), '其他'];
    return [...map.entries()].sort((a, b) => order.indexOf(a[0]) - order.indexOf(b[0]));
  }, [catalog]);

  const enabledCount = Object.values(enabledTools).filter(Boolean).length;

  const buildToolsPayload = (): AgentProfileTool[] =>
    Object.entries(enabledTools)
      .filter(([, on]) => on)
      .map(([tool_name]) => ({
        tool_name,
        enabled: true,
        requires_approval: Boolean(approvalTools[tool_name]),
        // 原样回传管理员配置，不再静默清空
        approval_sub_tools: approvalSubTools[tool_name] ?? [],
      }));

  const handleSave = async () => {
    if (!name.trim()) {
      setError('请填写智能体名称');
      return;
    }
    if (!systemPrompt.trim()) {
      setError('请填写系统提示词，它决定智能体的行为方式');
      return;
    }
    const parsedMaxSteps = maxSteps ? Number(maxSteps) : null;
    if (parsedMaxSteps !== null && (!Number.isFinite(parsedMaxSteps) || parsedMaxSteps < 1 || parsedMaxSteps > 2147483647)) {
      setError('最大步骤数需在 1 – 2147483647 之间');
      return;
    }
    // 「指定用户」的名单只能由管理员在后台配置。这里若不拦住，会提交
    // audience_user_ids: [] —— 后端 selected + 空名单 = 任何人（含创建者）都不可用，
    // 用户会看到自己刚改的智能体凭空消失。
    if (audienceTouchedRef.current && audienceMode === 'selected') {
      setError('「指定用户」需由管理员在后台配置名单；请先选「暂不开放」或「全体用户」，或联系管理员。');
      return;
    }
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      const payload = {
        name: name.trim(),
        description: description.trim(),
        system_prompt: systemPrompt.trim(),
        response_mode: responseMode,
        avatar,
        enabled: true,
        listed,
        visibility,
        // 启用范围只在自己明确改过时提交。此前这里硬编码 'all' + [],
        // 会把管理员配好的 ACL 悄悄清空（用户编辑个名字就丢权限配置）。
        ...(audienceTouchedRef.current
          ? { audience_mode: audienceMode, audience_user_ids: [] }
          : {}),
        max_steps: parsedMaxSteps,
        tools: buildToolsPayload(),
        skill_ids: selectedSkills,
        // 空数组 = 不限制（可检索所有有权限的知识库）
        knowledge_base_ids: selectedKbIds,
      };
      const saved = isEditing
        ? await updateAgentProfile(editingId, payload)
        : await createAgentProfile(payload);
      // 若新建主记录成功，即使后续 MCP 授权失败也把路由切为编辑态，避免重试重复创建
      if (!isEditing && saved.id) {
        navigate(`/agents/${saved.id}/edit`, { replace: true });
      }
      // MCP 授权走独立端点：新建的智能体此刻才有 id
      if (saved.id) {
        await setProfileMcpServers(
          saved.id,
          grantedMcpServers.map((server_name) => ({ server_name, enabled: true })),
        );
      }
      setNotice(isEditing ? '已保存修改' : `「${saved.name}」创建成功`);
      // 保存后刷新基线快照，避免跳转前误弹离开确认
      initialSnapshotRef.current = currentSnapshot();
      redirectTimerRef.current = window.setTimeout(() => navigate('/agents'), 700);
    } catch (err) {
      setError(err instanceof Error ? err.message : '保存失败');
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async () => {
    if (!isEditing) return;
    try {
      await deleteAgentProfile(editingId);
      setDeleteOpen(false);
      navigate('/agents');
    } catch (err) {
      setDeleteOpen(false);
      setError(err instanceof Error ? err.message : '删除失败');
    }
  };

  if (loading) {
    // 骨架屏而不是整页 spinner：800 行的编辑表单用 spinner 等待时，
    // 用户看到的是一片空白，既不知道在等什么，也不知道等多久。
    return (
      <div className="mx-auto w-full max-w-4xl px-5 py-10">
        <FormSkeleton />
      </div>
    );
  }

  return (
    <motion.div
      /* 挂载即可见：整页可见性不依赖 motion 入场（防懒加载竞态白屏） */
      initial={false}
      className="relative h-full w-full overflow-y-auto text-[var(--foreground)]"
    >
      <header className="sticky top-3 z-20 mx-auto mt-3 w-[calc(100%-2rem)] max-w-5xl rounded-2xl aos-glass-surface">
        <div className="mx-auto flex h-16 w-full max-w-5xl items-center justify-between px-5">
          <Button variant="ghost" onClick={goBack} className="gap-2">
            <ArrowLeft size={16} />
            返回商店
          </Button>
          <div className="flex items-center gap-2">
            {isEditing && (
              <Button
                variant="outline"
                onClick={() => setDeleteOpen(true)}
                className="gap-2 text-rose-600 hover:bg-rose-50 dark:hover:bg-rose-500/15"
              >
                <Trash2 size={15} />
                删除
              </Button>
            )}
            <Button onClick={handleSave} disabled={saving || Boolean(loadError)} className="gap-2">
              {saving ? <Loader2 size={15} className="animate-spin" /> : <Save size={15} />}
              {isEditing ? '保存' : '创建'}
            </Button>
          </div>
        </div>
      </header>

      <main className="relative z-10 mx-auto w-full max-w-5xl px-5 py-8 pb-24">
        <div className="mb-8">
          <p className="text-xs font-semibold uppercase tracking-[0.18em] text-[var(--muted-foreground)]">
            {isEditing ? 'Edit Agent' : 'New Agent'}
          </p>
          <h1 className="mt-1 text-3xl font-bold tracking-tight">
            {isEditing ? '编辑智能体' : '创建我的智能体'}
          </h1>
          <p className="mt-2 text-sm text-[var(--muted-foreground)]">
            定义它的身份与能力。工具决定它能做什么，风险工具建议开启「需人工审批」。
          </p>
        </div>

        {(error || notice) && (
          <div
            className={cn(
              'mb-5 flex items-center gap-2 rounded-xl border px-4 py-3 text-sm font-medium',
              error
                ? 'border-rose-200 bg-rose-50 text-rose-700'
                : 'border-emerald-200 bg-emerald-50 text-emerald-700',
            )}
          >
            {error ? '⚠' : <Check size={16} />}
            {error || notice}
          </div>
        )}

        {/* 左侧分区导航 + 右侧单区内容（Linear/Notion 设置页范式） */}
        <div className="grid gap-6 lg:grid-cols-[220px_1fr]">
          <nav className="aos-glass-rail flex gap-1 overflow-x-auto rounded-2xl p-2 lg:sticky lg:top-24 lg:h-fit lg:flex-col lg:gap-1" aria-label="编辑分区">
            {SECTION_META.map(({ key, label, icon: Icon }) => {
              const active = tab === key;
              return (
                <button
                  key={key}
                  type="button"
                  onClick={() => setTab(key)}
                  className={cn(
                    'flex shrink-0 items-center gap-2.5 rounded-xl px-3 py-2.5 text-left transition-all lg:w-full',
                    active
                      ? 'bg-[var(--primary)]/10 text-[var(--primary)] shadow-xs ring-1 ring-[var(--primary)]/20'
                      : 'text-[var(--muted-foreground)] hover:bg-[var(--surface-2)]/70 hover:text-[var(--foreground)]',
                  )}
                  aria-current={active ? 'page' : undefined}
                >
                  <Icon size={15} className="shrink-0" />
                  <span className="min-w-0 flex-1">
                    <span className="block text-sm font-semibold whitespace-nowrap">{label}</span>
                    <span className="hidden text-[11px] lg:block lg:mt-0.5 lg:text-left lg:text-[10px] lg:leading-tight">
                      {sectionSummary(key)}
                    </span>
                  </span>
                  <span className="hidden text-[10px] tabular-nums text-[var(--muted-foreground)] lg:block">
                    {sectionCount(key)}
                  </span>
                </button>
              );
            })}
          </nav>

          {/* key=tab：切换分区时重放入场动画（CSS 驱动，不依赖 rAF） */}
          <div key={tab} className="min-w-0 [animation:admin-stage-in_0.4s_cubic-bezier(0.16,1,0.3,1)_both]">
        {tab === 'basic' && (
          <section className="admin-card p-5">
            <h2 className="mb-4 text-sm font-semibold uppercase tracking-[0.12em] text-[var(--muted-foreground)]">
              基本信息
            </h2>
            <label className="mb-4 block">
              <span className="mb-1.5 block text-sm font-medium">名称 *</span>
              <Input
                value={name}
                onChange={(e: React.ChangeEvent<HTMLInputElement>) => setName(e.target.value)}
                placeholder="例如：运维值班助手"
                maxLength={120}
              />
            </label>
            <label className="mb-4 block">
              <span className="mb-1.5 block text-sm font-medium">一句话介绍</span>
              <textarea
                value={description}
                onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => setDescription(e.target.value)}
                placeholder="它擅长什么？什么场景下找它？"
                rows={2}
                maxLength={200}
                className="w-full resize-none rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-2)] px-3 py-2 text-sm outline-none transition-colors focus:border-[var(--ring)]"
              />
            </label>

            <div className="mb-4">
              <span className="mb-1.5 block text-sm font-medium">工作模式</span>
              <div className="grid grid-cols-2 gap-2">
                {MODE_OPTIONS.map((option) => (
                  <button
                    key={option.value}
                    type="button"
                    onClick={() => toggleMode(option.value)}
                    className={cn(
                      'rounded-lg border px-3 py-2 text-left transition-all',
                      responseMode === option.value
                        ? 'border-brand-500 bg-brand-500/10'
                        : 'border-[var(--border-subtle)] hover:bg-[var(--surface-2)]',
                    )}
                  >
                    <span className="block text-sm font-semibold">{option.label}</span>
                    <span className="mt-0.5 block text-[11px] text-[var(--muted-foreground)]">
                      {option.hint}
                    </span>
                  </button>
                ))}
              </div>
            </div>

            <div className="mb-4">
              <span className="mb-1.5 block text-sm font-medium">上架到智能体商店</span>
              {isAdminViewer ? (
                <>
                  <button
                    type="button"
                    onClick={() => setListed((v) => !v)}
                    role="switch"
                    aria-checked={listed}
                    className={cn(
                      'flex w-full items-center justify-between rounded-lg border px-3 py-2.5 text-left transition-colors',
                      listed
                        ? 'border-brand-500 bg-brand-500/10'
                        : 'border-[var(--border-subtle)] hover:bg-[var(--surface-2)]',
                    )}
                  >
                    <span>
                      <span className="block text-sm font-semibold">
                        {listed ? '已上架' : '未上架'}
                      </span>
                      <span className="mt-0.5 block text-[11px] text-[var(--muted-foreground)]">
                        {listed
                          ? '其他用户能在智能体商店看到并使用它'
                          : '只有你自己能在「我的智能体」里用'}
                      </span>
                    </span>
                    <span
                      className={cn(
                        'relative h-5 w-9 shrink-0 rounded-full transition-colors',
                        listed ? 'bg-[var(--primary)]' : 'bg-[var(--surface-3)]',
                      )}
                    >
                      <span
                        className={cn(
                          'absolute top-0.5 h-4 w-4 rounded-full bg-[var(--surface-1)] transition-transform',
                          listed ? 'translate-x-4' : 'translate-x-0.5',
                        )}
                      />
                    </span>
                  </button>
                  <p className="mt-1.5 text-[11px] leading-relaxed text-[var(--muted-foreground)]">
                    上架决定商店里有没有它；「启用范围」（管理后台）决定上架后谁能用。
                  </p>
                </>
              ) : (
                <p className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-2)] px-3 py-2.5 text-xs leading-relaxed text-[var(--muted-foreground)]">
                  自建智能体默认不上架 —— 上架是平台级动作，需要管理员审核。
                  你可以先把智能体做好，再联系管理员上架到商店。
                </p>
              )}
            </div>

            <div className="mb-4">
              <span className="mb-1.5 block text-sm font-medium">图标</span>
              <input
                type="search"
                value={iconSearch}
                onChange={(e) => setIconSearch(e.target.value)}
                placeholder="搜索图标（如：网站、邮件、数据）…"
                className="mb-2 w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-0)] px-3 py-1.5 text-xs text-[var(--foreground)] outline-none placeholder:text-[var(--muted-foreground)] focus:border-[var(--border-strong)]"
              />
              <div className="flex max-h-44 flex-wrap gap-2 overflow-y-auto pr-1">
                {AVATAR_CHOICES
                  .filter(({ key, label }) => !iconSearch.trim() || label.includes(iconSearch.trim()) || key.includes(iconSearch.trim().toLowerCase()))
                  .map(({ key, label, Icon, tone }) => (
                    <button
                      key={key}
                      type="button"
                      onClick={() => setAvatar(key)}
                      title={label}
                      aria-label={`图标：${label}`}
                      className={cn(
                        'flex h-9 w-9 items-center justify-center rounded-lg border transition-all',
                        tone,
                        avatar === key
                          ? 'border-[var(--primary)] bg-[var(--primary)]/10 ring-2 ring-[var(--ring-halo)]'
                          : 'border-[var(--border-subtle)] hover:bg-[var(--surface-2)]',
                      )}
                    >
                      <Icon size={16} />
                    </button>
                  ))}
                {AVATAR_CHOICES.filter(({ key, label }) => !iconSearch.trim() || label.includes(iconSearch.trim()) || key.includes(iconSearch.trim().toLowerCase())).length === 0 && (
                  <span className="text-xs text-[var(--muted-foreground)]">没有匹配的图标</span>
                )}
              </div>
            </div>

            <label className="block">
              <span className="mb-1.5 block text-sm font-medium">最大步骤数（可选）</span>
              <Input
                value={maxSteps}
                onChange={(e: React.ChangeEvent<HTMLInputElement>) => setMaxSteps(e.target.value.replace(/\D/g, ''))}
                placeholder="留空使用系统默认"
                inputMode="numeric"
              />
              <span className="mt-1 block text-[11px] text-[var(--muted-foreground)]">
                单轮对话允许的最大工具调用轮次
              </span>
            </label>

            {/* 启用范围：谁能看见并使用这个智能体 */}
            <div className="block">
              <span className="mb-1.5 block text-sm font-medium">启用范围</span>
              <div className="grid gap-2 sm:grid-cols-3">
                {(
                  [
                    ['none', '暂不开放', '别人看不到也用不了'],
                    ['all', '全体用户', '所有登录用户可见可用'],
                    ['selected', '指定用户', '需管理员在后台指定名单'],
                  ] as ['none' | 'all' | 'selected', string, string][]
                ).map(([value, label, hint]) => (
                  <button
                    key={value}
                    type="button"
                    onClick={() => { audienceTouchedRef.current = true; setAudienceMode(value); }}
                    className={cn(
                      'rounded-lg border px-3 py-2 text-left transition-all',
                      audienceMode === value
                        ? 'border-[var(--foreground)] bg-[var(--surface-2)] shadow-sm'
                        : 'border-[var(--border-subtle)] hover:border-[var(--border-medium)]',
                    )}
                  >
                    <span className="block text-sm font-semibold text-[var(--foreground)]">
                      {label}
                    </span>
                    <span className="mt-0.5 block text-[11px] font-medium text-[var(--muted-foreground)]">
                      {hint}
                    </span>
                  </button>
                ))}
              </div>
              <span className="mt-1.5 block text-[11px] text-[var(--muted-foreground)]">
                「指定用户」需要在管理后台配置名单；这里选不了具体的人。
              </span>
            </div>
          </section>


        )}

        {/* 提示词分区：原本塞在"行为设定"卡片里，拆成独立分区 */}
        {tab === 'prompt' && (
          <section className="admin-card p-5">
            <h2 className="mb-4 text-sm font-semibold uppercase tracking-[0.12em] text-[var(--muted-foreground)]">
              提示词
            </h2>
            <label className="block">
              <span className="mb-1.5 block text-sm font-medium">系统提示词 *</span>
              <textarea
                value={systemPrompt}
                onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => setSystemPrompt(e.target.value)}
                rows={20}
                placeholder={'你是公司数据平台的值守助手。\n\n职责：\n1. 接到巡检任务先给出检查清单\n2. 只引用知识库中的口径，不臆造数字\n\n约束：\n- 涉及生产变更的操作必须先说明风险并请求确认'}
                className="w-full resize-y rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-2)] px-3 py-2 font-mono text-sm leading-relaxed outline-none transition-colors focus:border-[var(--ring)]"
              />
              <span className="mt-1.5 block text-[11px] text-[var(--muted-foreground)]">
                这段文字会作为系统指令发送给模型，建议写清职责、边界与输出风格
              </span>
            </label>
          </section>
        )}

        {/* 技能绑定（tab=skill） */}
        {tab === 'skill' && (
          <section className="admin-card p-5">
            <h2 className="text-sm font-semibold uppercase tracking-[0.12em] text-[var(--muted-foreground)]">
              技能
            </h2>
            <p className="mt-1 text-xs text-[var(--muted-foreground)]">
              技能是"按什么流程做事"的说明书（如周报格式、巡检清单），与工具互补。
            </p>
            {skills.length === 0 ? (
              <div className="mt-4 rounded-xl border border-dashed border-[var(--border-subtle)]">
                <EmptyState
                  size="compact"
                  icon={<BookOpen className="size-4" />}
                  title="暂无可用技能"
                  description="技能是「按什么流程做事」的说明书（如周报格式、巡检清单），由管理员在管理后台统一维护。技能创建后会自动出现在这里。"
                />
              </div>
            ) : (
              <div className="mt-4 grid gap-2 sm:grid-cols-2">
                {skills.map((skill) => {
                  const on = selectedSkills.includes(skill.id);
                  return (
                    <button
                      key={skill.id}
                      type="button"
                      onClick={() =>
                        setSelectedSkills((prev) =>
                          on ? prev.filter((id) => id !== skill.id) : [...prev, skill.id],
                        )
                      }
                      className={cn(
                        'flex items-start gap-2.5 rounded-xl border px-3 py-2.5 text-left transition-all',
                        on
                          ? 'border-brand-500 bg-brand-500/5'
                          : 'border-[var(--border-subtle)] hover:bg-[var(--surface-2)]',
                      )}
                    >
                      <span
                        className={cn(
                          'mt-0.5 flex h-4 w-4 flex-shrink-0 items-center justify-center rounded border',
                          on ? 'border-brand-500 bg-brand-500 text-white' : 'border-[var(--border-medium)]',
                        )}
                      >
                        {on && <Check size={11} />}
                      </span>
                      <span className="min-w-0">
                        <span className="block text-sm font-medium">{skill.name}</span>
                        <span className="block truncate text-[11px] text-[var(--muted-foreground)]">
                          {skill.description || skill.slug}
                        </span>
                      </span>
                    </button>
                  );
                })}
              </div>
            )}
          </section>
        )}

        {/* MCP：说明当前可用范围 */}
        {tab === 'mcp' && (
          <section className="admin-card p-5">
            <h2 className="text-sm font-semibold uppercase tracking-[0.12em] text-[var(--muted-foreground)]">MCP</h2>
            <p className="mt-2 text-sm leading-relaxed text-[var(--muted-foreground)]">
              MCP 工具在「管理后台 → 集成管理」里给智能体授权服务器后自动可用（形如 mcp__服务器__工具），不在此清单勾选。
            </p>
          </section>
        )}

        {/* 知识库：绑定用户自己的 + 公开的知识库；可创建库、上传文档 */}
        {tab === 'knowledge' && (
          <section className="admin-card p-5">
            <h2 className="text-sm font-semibold uppercase tracking-[0.12em] text-[var(--muted-foreground)]">知识库</h2>
            <p className="mt-2 text-sm leading-relaxed text-[var(--muted-foreground)]">
              勾选后，该智能体回答时只检索这些知识库。不勾任何一项 = 不限制，可检索你有权限的全部知识库。
              需先在「工具」页启用「知识库检索」工具。
            </p>

            <div className="mt-4 flex flex-wrap items-center gap-2">
              <input
                type="search"
                value={kbSearch}
                onChange={(e) => setKbSearch(e.target.value)}
                placeholder="搜索知识库…"
                className="min-w-40 flex-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-0)] px-3 py-1.5 text-xs text-[var(--foreground)] outline-none placeholder:text-[var(--muted-foreground)] focus:border-[var(--border-strong)]"
              />
              <button
                type="button"
                onClick={() => void (async () => {
                  const name = newKbName.trim() || `我的知识库 ${Date.now().toString().slice(-6)}`;
                  try {
                    const kb = await createKnowledgeBase({ name, scope: 'personal', visibility: 'public' });
                    setKbList((prev) => [kb, ...prev]);
                    setSelectedKbIds((prev) => [...prev, kb.id]);
                    setNewKbName('');
                    toast.success('知识库已创建并绑定');
                  } catch (err) { toast.error(toastError(err, '创建知识库失败')); }
                })()}
                className="aos-pill-btn !text-xs"
              >
                <Plus size={13} /> 新建知识库
              </button>
            </div>
            <input
              value={newKbName}
              onChange={(e) => setNewKbName(e.target.value)}
              placeholder="新库名称（留空自动生成）"
              className="mt-2 w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-0)] px-3 py-1.5 text-xs text-[var(--foreground)] outline-none placeholder:text-[var(--muted-foreground)]"
            />

            <div className="mt-3 flex flex-col gap-1.5">
              {kbLoading && <p className="text-xs text-[var(--muted-foreground)]">加载知识库…</p>}
              {!kbLoading && kbList.filter((kb) => !kbSearch.trim() || (kb.name || '').includes(kbSearch.trim())).length === 0 && (
                <p className="text-xs text-[var(--muted-foreground)]">没有可见的知识库，先新建一个吧</p>
              )}
              {kbList
                .filter((kb) => !kbSearch.trim() || (kb.name || '').includes(kbSearch.trim()))
                .map((kb) => {
                  const checked = selectedKbIds.includes(kb.id);
                  return (
                    <div key={kb.id} className="flex items-center gap-2 rounded-lg border border-[var(--border-subtle)] px-3 py-2">
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => setSelectedKbIds((prev) => checked ? prev.filter((id) => id !== kb.id) : [...prev, kb.id])}
                        className="size-4 shrink-0 accent-[var(--primary)]"
                      />
                      <div className="min-w-0 flex-1">
                        <p className="truncate text-xs font-semibold text-[var(--foreground)]">{kb.name}</p>
                        <p className="text-[10.5px] text-[var(--muted-foreground)]">
                          {kb.visibility === 'public' ? '公开' : kb.visibility === 'restricted' ? '受限' : '私有'} · {kb.scope === 'personal' ? '个人' : '组织'} · {kb.document_count ?? 0} 文档
                        </p>
                      </div>
                      <label className="cursor-pointer rounded-lg border border-[var(--border-subtle)] px-2 py-1 text-[10.5px] text-[var(--muted-foreground)] hover:bg-[var(--surface-2)]">
                        {uploadingKbId === kb.id ? '上传中…' : '上传文档'}
                        <input
                          type="file"
                          accept=".pdf,.docx,.md,.markdown,.html,.htm,.txt"
                          className="hidden"
                          onChange={(e) => void (async () => {
                            const file = e.target.files?.[0];
                            if (!file) return;
                            setUploadingKbId(kb.id);
                            try {
                              await uploadDocument(kb.id, file);
                              toast.success('文档已上传，正在后台编译');
                            } catch (err) { toast.error(toastError(err, '上传失败')); }
                            finally { setUploadingKbId(null); e.target.value = ''; }
                          })()}
                        />
                      </label>
                    </div>
                  );
                })}
            </div>
          </section>
        )}

        {/* MCP 服务器授权：按需挂载 —— 每个智能体只挂自己需要的 MCP 服务 */}
        {tab === 'mcp' && mcpServers.length > 0 && (
          <section className="admin-card p-5">
            <h2 className="text-sm font-semibold uppercase tracking-[0.12em] text-[var(--muted-foreground)]">
              可连接的 MCP 服务
            </h2>
            <p className="mt-2 text-sm leading-relaxed text-[var(--muted-foreground)]">
              勾选后该智能体才能调用对应 MCP 服务的工具。标记「需授权」的服务默认对所有智能体关闭，
              必须在下方显式勾选才能使用 —— 内网爬虫类服务即属此类。
            </p>
            <div className="mt-3 flex flex-col gap-1.5">
              {mcpServers.map((s) => {
                const on = grantedMcpServers.includes(s.name);
                return (
                  <button
                    key={s.name}
                    type="button"
                    onClick={() => toggleMcpServer(s.name)}
                    role="switch"
                    aria-checked={on}
                    aria-label={`授权 ${s.name}`}
                    className={cn(
                      'flex items-start gap-3 rounded-lg px-2.5 py-2 text-left transition-colors',
                      on ? 'bg-[var(--surface-1)]' : 'hover:bg-[var(--surface-1)]/60',
                    )}
                  >
                    <span
                      className={cn(
                        'mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded border',
                        on
                          ? 'border-brand-500 bg-brand-500 text-white'
                          : 'border-[var(--border-medium)]',
                      )}
                    >
                      {on && <Check size={11} />}
                    </span>
                    <span className="min-w-0">
                      <span className="flex items-center gap-2 text-sm font-medium">
                        {s.name}
                        <Badge variant="neutral" size="sm">
                          {s.transport}
                        </Badge>
                        {!s.user_accessible && (
                          <Badge variant="info" size="sm">
                            需授权
                          </Badge>
                        )}
                        {!s.verify_tls && (
                          <Badge variant="warning" size="sm">
                            自签证书
                          </Badge>
                        )}
                      </span>
                      <span className="block truncate text-[11px] text-[var(--muted-foreground)]">
                        {s.description || s.url || s.command || ''}
                      </span>
                    </span>
                  </button>
                );
              })}
            </div>
          </section>
        )}

        {/* 工具配置 */}
        {tab === 'tool' && (
        <section className="admin-card p-5">
          <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="text-sm font-semibold uppercase tracking-[0.12em] text-[var(--muted-foreground)]">
                可用工具
              </h2>
              <p className="mt-1 text-xs text-[var(--muted-foreground)]">
                已启用 {enabledCount} / {catalog.length} 个 · 带盾标的工具建议开启人工审批
              </p>
            </div>
            <div className="flex gap-2">
              <Button
                variant="outline"
                size="sm"
                onClick={() => {
                  setEnabledTools(Object.fromEntries(catalog.map((c) => [c.name, true])));
                }}
              >
                全选
              </Button>
              <Button
                variant="outline"
                size="sm"
                onClick={() => {
                  setEnabledTools({});
                }}
              >
                清空
              </Button>
            </div>
          </div>

          <div className="grid gap-4 md:grid-cols-2">
            {grouped.map(([category, items]) => (
              <div key={category} className="admin-inset rounded-xl p-3">
                <p className="mb-2 text-xs font-semibold uppercase tracking-[0.1em] text-[var(--muted-foreground)]">
                  {category}
                </p>
                <div className="flex flex-col gap-1">
                  {items.map((item) => {
                    const on = Boolean(enabledTools[item.name]);
                    const needsApproval = Boolean(approvalTools[item.name]);
                    return (
                      <div
                        key={item.name}
                        className={cn(
                          'flex items-start gap-3 rounded-lg px-2.5 py-2 transition-colors',
                          on ? 'bg-[var(--surface-1)]' : 'hover:bg-[var(--surface-1)]/60',
                        )}
                      >
                        <button
                          type="button"
                          onClick={() => toggleTool(item.name)}
                          role="switch"
                          aria-checked={on}
                          aria-label={`启用 ${item.label}`}
                          className={cn(
                            'mt-0.5 flex h-5 w-9 flex-shrink-0 items-center rounded-full p-0.5 transition-colors',
                            on ? 'bg-brand-500' : 'bg-[var(--border-medium)]',
                          )}
                        >
                          <span
                            className={cn(
                              'block h-4 w-4 rounded-full bg-[var(--surface-1)] shadow transition-transform',
                              on && 'translate-x-4',
                            )}
                          />
                        </button>
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-2">
                            <span className="text-sm font-semibold">{item.label}</span>
                            <code className="rounded bg-[var(--surface-2)] px-1 py-0.5 text-[10px] text-[var(--muted-foreground)]">
                              {item.name}
                            </code>
                            {on && item.approval_scope?.length ? (
                              <Badge variant="warning" size="sm">
                                <ShieldAlert size={11} />
                                高风险
                              </Badge>
                            ) : null}
                          </div>
                          <p className="mt-0.5 text-[11px] leading-relaxed text-[var(--muted-foreground)]">
                            {item.description}
                          </p>
                        </div>
                        {on && (
                          <label className="flex flex-shrink-0 cursor-pointer items-center gap-1.5 text-[11px] text-[var(--muted-foreground)]">
                            <input
                              type="checkbox"
                              checked={needsApproval}
                              onChange={() => toggleApproval(item.name)}
                              className="h-3.5 w-3.5 accent-amber-500"
                            />
                            需审批
                          </label>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            ))}
          </div>
        </section>
        )}
        </div>
        </div>

        {/* 底部操作条 */}
        <div className="sticky bottom-3 z-20 mx-auto mb-3 w-[calc(100%-2rem)] max-w-5xl rounded-2xl aos-glass-rail shadow-xl">
          <div className="mx-auto flex w-full max-w-5xl items-center justify-between px-5 py-3">
            <p className="text-xs text-[var(--muted-foreground)]">
              {enabledCount > 0 ? (
                <>将启用 {enabledCount} 个工具</>
              ) : (
                <>未选择工具，智能体只能进行纯文本对话</>
              )}
            </p>
            <div className="flex gap-2">
              <Button variant="outline" onClick={goBack}>
                取消
              </Button>
              <Button onClick={handleSave} disabled={saving || Boolean(loadError)} className="gap-2">
                {saving ? <Loader2 size={15} className="animate-spin" /> : <Check size={15} />}
                {isEditing ? '保存修改' : '创建智能体'}
              </Button>
            </div>
          </div>
        </div>

        {/* 删除确认 */}
        <AlertDialog open={deleteOpen} onOpenChange={setDeleteOpen}>
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>删除智能体</AlertDialogTitle>
              <AlertDialogDescription>
                确定删除「{name.trim() || '未命名'}」吗？删除后无法恢复，用户将无法继续使用该智能体。
              </AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel>取消</AlertDialogCancel>
              <AlertDialogAction
                className="bg-rose-600 text-white hover:bg-rose-600/90"
                onClick={(event) => {
                  event.preventDefault();
                  void handleDelete();
                }}
              >
                确认删除
              </AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>

        {/* 离开确认 */}
        <AlertDialog open={leaveOpen} onOpenChange={setLeaveOpen}>
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>放弃未保存的更改？</AlertDialogTitle>
              <AlertDialogDescription>
                当前智能体配置有尚未保存的修改，离开将丢失这些内容。
              </AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel>继续编辑</AlertDialogCancel>
              <AlertDialogAction
                className="bg-rose-600 text-white hover:bg-rose-600/90"
                onClick={() => {
                  setLeaveOpen(false);
                  backtrack();
                }}
              >
                放弃更改
              </AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
      </main>
    </motion.div>
  );
};
