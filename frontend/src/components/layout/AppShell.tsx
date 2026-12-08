import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Outlet, useLocation, useNavigate } from 'react-router-dom';
import { AnimatePresence, motion } from 'motion/react';
import { toast } from 'sonner';
import {
  ArrowLeft,
  BarChart2,
  BookOpen,
  Bot,
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Cpu,
  Loader2,
  LogOut,
  Mail,
  Menu,
  MessageSquare,
  MessageSquareText,
  Palette,
  PanelLeftOpen,
  Pencil,
  Plug,
  Plus,
  Search,
  Sparkles,
  Trash2,
  Webhook,
  X,
} from 'lucide-react';
import { ThemeToggle } from '../ui/ThemeToggle';
import { Logo } from '../Logo';
import { getAgentIcon } from '../ui/AgentIcon';
import { ADMIN_NAV_GROUPS, canAccessAdminTab } from '../../config/adminNav';
import { useForesight } from '@foresightjs/react';
import { prefetchRoute } from '../../lib/foresight';
import { cn, CHART_COLORS, formatNumber, formatTokenNumber, formatDay } from '../../lib/utils';
import { getStoredUser } from '@/services/authTokenStore';
import { getLoginMode } from '../../services/authService';
import { useCanEnterAdmin } from '../../hooks/usePermission';
import { useChatStore } from '../../stores/chatStore';
import { useAdminHeaderStore } from '../../stores/adminHeaderStore';
import { reconcileBackendWithLocal } from '@/lib/sessionMerge';
import { listSessions, deleteSession as deleteSessionApi, getSessionMessages } from '../../services/agentService';
import { listIntegrations, getIntegration, connectIntegration, credentialFieldsOf, type IntegrationSystem, type CredentialField } from '../../services/integrationService';
import { getMyUsage, type MyUsageData } from '../../services/dashboardService';
import { getEmailStatus, saveEmailCredentials } from '../../services/emailService';
import { renameSession } from '../../services/agentService';
import { Input } from '@/components/shadcn/input';
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from '@/components/shadcn/alert-dialog';
import type { Session } from '../../types';

type SidebarPanel = 'nav' | 'chats' | 'admin';
type UtilityModalType = 'market' | 'email' | 'usage' | null;

interface NavItem {
  key: string;
  label: string;
  path: string;
  badge?: string;
  icon: React.ComponentType<{ size?: number; className?: string }>;
  match: (pathname: string) => boolean;
}

/** 常见邮箱服务商的 IMAP/SMTP 配置。
 *
 * 为什么需要：此前表单默认值是腾讯**企业**邮箱（imap.exmail.qq.com），
 * 个人 QQ 邮箱用户不改主机就会一直「登录失败」——两套服务的域名不同。
 * 这里按邮箱后缀自动识别，用户只需填地址和授权码。
 */
const EMAIL_PROVIDERS: Array<{
  match: RegExp;
  label: string;
  imap_host: string;
  imap_port: string;
  smtp_host: string;
  smtp_port: string;
  /** 该服务商是否必须用「授权码」而非登录密码 */
  needsAppPassword?: boolean;
}> = [
  { match: /@qq\.com$/i, label: 'QQ 邮箱', imap_host: 'imap.qq.com', imap_port: '993', smtp_host: 'smtp.qq.com', smtp_port: '465', needsAppPassword: true },
  { match: /@(foxmail|vip\.qq)\.com$/i, label: 'QQ 邮箱', imap_host: 'imap.qq.com', imap_port: '993', smtp_host: 'smtp.qq.com', smtp_port: '465', needsAppPassword: true },
  { match: /@exmail\.qq\.com$/i, label: '腾讯企业邮箱', imap_host: 'imap.exmail.qq.com', imap_port: '993', smtp_host: 'smtp.exmail.qq.com', smtp_port: '465' },
  { match: /@(163|126)\.com$/i, label: '网易邮箱', imap_host: 'imap.163.com', imap_port: '993', smtp_host: 'smtp.163.com', smtp_port: '465', needsAppPassword: true },
  { match: /@yeah\.net$/i, label: '网易邮箱', imap_host: 'imap.yeah.net', imap_port: '993', smtp_host: 'smtp.yeah.net', smtp_port: '465', needsAppPassword: true },
  { match: /@(gmail|googlemail)\.com$/i, label: 'Gmail', imap_host: 'imap.gmail.com', imap_port: '993', smtp_host: 'smtp.gmail.com', smtp_port: '465', needsAppPassword: true },
  { match: /@outlook\.(com|cn)$/i, label: 'Outlook', imap_host: 'outlook.office365.com', imap_port: '993', smtp_host: 'smtp.office365.com', smtp_port: '587' },
  { match: /@(hotmail|live)\.com$/i, label: 'Outlook', imap_host: 'outlook.office365.com', imap_port: '993', smtp_host: 'smtp.office365.com', smtp_port: '587' },
  { match: /@(sina|sohu|139|aliyun)\.com$/i, label: '常用邮箱', imap_host: '', imap_port: '993', smtp_host: '', smtp_port: '465' },
];

function detectEmailProvider(address: string) {
  const trimmed = address.trim();
  if (!trimmed.includes('@')) return null;
  return EMAIL_PROVIDERS.find((p) => p.match.test(trimmed)) ?? null;
}

const PRIMARY_NAV: NavItem[] = [
  { key: 'home', label: '创作首页', path: '/', icon: Sparkles, match: (p) => p === '/' },
  { key: 'chat', label: '对话工作台', path: '/chat', icon: MessageSquareText, match: (p) => p.startsWith('/chat') },
  { key: 'agents', label: 'AI 智能体', path: '/agents', icon: Bot, match: (p) => p.startsWith('/agents') },
  { key: 'canvas', label: '创作画布', path: '/canvas', icon: Palette, match: (p) => p.startsWith('/canvas') },
  { key: 'knowledge', label: '知识库', path: '/knowledge', icon: BookOpen, match: (p) => p.startsWith('/knowledge') },
];

/** 最近会话按钮：Foresight 预测到用户将点击时，预热该会话消息（幂等读取）。 */
const PrefetchSessionButton: React.FC<{
  sessionId: string;
  title: string;
  isCurrent: boolean;
  icon: React.ReactNode;
  onClick: () => void;
  /** 双击进入重命名（最近会话区没有 hover 按钮，用双击更自然） */
  onRename?: () => void;
}> = ({ sessionId, title, isCurrent, icon, onClick, onRename }) => {
  const { elementRef } = useForesight<HTMLButtonElement>({
    name: `session:${sessionId}`,
    callback: () => {
      if (isCurrent) return;
      // 仅预热服务端/浏览器缓存，不写任何状态；结果丢弃，失败静默
      void getSessionMessages(sessionId).catch(() => undefined);
    },
  });
  return (
    <button
      ref={elementRef}
      type="button"
      onClick={onClick}
      onDoubleClick={(e) => {
        if (!onRename) return;
        e.preventDefault();
        onRename();
      }}
      title={onRename ? `${title}（双击重命名）` : title}
      className={cn(
        'aos-nav-item !items-start !py-2 !text-[12.5px]',
        isCurrent && 'bg-[var(--surface-2)] text-[var(--foreground)] font-semibold',
      )}
    >
      {icon}
      <span className="line-clamp-2 flex-1 leading-snug">{title || '未命名对话'}</span>
    </button>
  );
};

/** 主导航按钮：Foresight 预测到用户将点击时，提前预取对应路由 chunk。 */
const PrefetchNavButton: React.FC<{
  path: string;
  label: string;
  badge?: string;
  Icon: React.ComponentType<{ size?: number; className?: string }>;
  active: boolean;
  onClick: () => void;
}> = ({ path, label, badge, Icon, active, onClick }) => {
  const { elementRef } = useForesight<HTMLButtonElement>({
    name: `nav:${path}`,
    callback: () => prefetchRoute(path),
  });
  return (
    <button
      ref={elementRef}
      type="button"
      onClick={onClick}
      aria-current={active ? 'page' : undefined}
      className={cn('aos-nav-item justify-between', active && 'active')}
    >
      <span className="flex items-center gap-2.5 truncate">
        <Icon size={16} className="shrink-0" />
        <span className="truncate">{label}</span>
      </span>
      {badge && (
        <span className="aos-nav-badge rounded-full px-1.5 py-0.5 text-[10.5px] font-medium tabular-nums">
          {badge}
        </span>
      )}
    </button>
  );
};

/** 会话图标：全站统一按智能体 avatar 取（与智能体广场/编辑器一致）。 */
function getSessionTone(avatar?: string | null): {
  toneClass: string;
  Icon: React.ComponentType<{ size?: number; className?: string }>;
} {
  const { Icon, tone } = getAgentIcon(avatar);
  return { toneClass: tone, Icon };
}

/** 按天 token / 运行次数趋势：SVG 双折线 + hover 交互详情。 */
const UsageTrendChart: React.FC<{ points: { date: string; runs: number; tokens: number }[] }> = ({ points }) => {
  const [hover, setHover] = React.useState<number | null>(null);
  if (points.length === 0) {
    return (
      <div className="flex h-36 items-center justify-center rounded-xl border border-dashed border-[var(--border-subtle)] text-[11px] text-[var(--muted-foreground)]">
        暂无趋势数据
      </div>
    );
  }
  const W = 640;
  const H = 160;
  const PAD_L = 8;
  const PAD_R = 8;
  const PAD_T = 12;
  const PAD_B = 22;
  const maxTokens = Math.max(...points.map((p) => p.tokens), 1);
  const maxRuns = Math.max(...points.map((p) => p.runs), 1);
  const stepX = (W - PAD_L - PAD_R) / Math.max(points.length - 1, 1);
  const x = (i: number) => PAD_L + i * stepX;
  const yT = (v: number) => PAD_T + (1 - v / maxTokens) * (H - PAD_T - PAD_B);
  const yR = (v: number) => PAD_T + (1 - v / maxRuns) * (H - PAD_T - PAD_B);
  const tokenPath = points.map((p, i) => `${i === 0 ? 'M' : 'L'} ${x(i)} ${yT(p.tokens)}`).join(' ');
  const tokenArea = `${tokenPath} L ${x(points.length - 1)} ${H - PAD_B} L ${x(0)} ${H - PAD_B} Z`;
  const runsPath = points.map((p, i) => `${i === 0 ? 'M' : 'L'} ${x(i)} ${yR(p.runs)}`).join(' ');
  const last = points.length - 1;
  const active = hover !== null ? points[hover] : null;

  return (
    <div className="space-y-1.5">
      <div className="flex items-center gap-3 text-[10.5px] font-medium text-[var(--muted-foreground)]">
        <span className="flex items-center gap-1"><span className="h-2 w-2 rounded-full bg-[#0ea5e9]" />Token</span>
        <span className="flex items-center gap-1"><span className="h-2 w-2 rounded-full bg-[#0d9488]" />运行次数</span>
        <span className="ml-auto tabular-nums">
          {active ? `${formatDay(active.date)} · ${formatTokenNumber(active.tokens)} tokens · ${active.runs} 次` : `峰值 ${formatTokenNumber(maxTokens)} tokens / ${maxRuns} 次`}
        </span>
      </div>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="h-40 w-full"
        preserveAspectRatio="none"
        role="img"
        aria-label="按天 token 与运行次数趋势"
        onMouseLeave={() => setHover(null)}
      >
        <defs>
          <linearGradient id="usageTokenGradient" x1="0" x2="0" y1="0" y2="1">
            <stop offset="0%" stopColor="#0ea5e9" stopOpacity={0.35} />
            <stop offset="100%" stopColor="#0ea5e9" stopOpacity={0.02} />
          </linearGradient>
        </defs>
        {[0.25, 0.5, 0.75, 1].map((f) => (
          <line key={f} x1={PAD_L} x2={W - PAD_R} y1={PAD_T + f * (H - PAD_T - PAD_B)} y2={PAD_T + f * (H - PAD_T - PAD_B)} stroke="var(--border-subtle)" strokeDasharray="4 6" strokeWidth={1} />
        ))}
        <path d={tokenArea} fill="url(#usageTokenGradient)" />
        <path d={tokenPath} fill="none" stroke="#0ea5e9" strokeWidth={2.5} strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke" />
        <path d={runsPath} fill="none" stroke="#0d9488" strokeWidth={2.5} strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke" />
        {active && (
          <line x1={x(hover!)} x2={x(hover!)} y1={PAD_T} y2={H - PAD_B} stroke="var(--foreground)" strokeOpacity={0.35} strokeDasharray="3 3" strokeWidth={1} />
        )}
        {points.map((p, i) => (
          <circle key={p.date} cx={x(i)} cy={yT(p.tokens)} r={7} fill="transparent" className="cursor-crosshair"
            onMouseEnter={() => setHover(i)} />
        ))}
        <circle cx={x(active ? hover! : last)} cy={yT(active ? active.tokens : points[last].tokens)} r={3.5} fill="#0ea5e9" />
        <circle cx={x(active ? hover! : last)} cy={yR(active ? active.runs : points[last].runs)} r={3.5} fill="#0d9488" />
      </svg>
      <div className="flex justify-between text-[10px] tabular-nums text-[var(--muted-foreground)]">
        <span>{formatDay(points[0].date)}</span>
        <span>{formatDay(points[Math.floor(last / 2)].date)}</span>
        <span>{formatDay(points[last].date)}</span>
      </div>
    </div>
  );
};

/** 按模型 token 占比：横向堆叠条 + 图例。 */
const UsageModelShare: React.FC<{ models: { name: string; tokens: number; runs: number }[] }> = ({ models }) => {
  const top = [...models].sort((a, b) => b.tokens - a.tokens).slice(0, 6);
  const total = models.reduce((sum, m) => sum + m.tokens, 0);
  if (top.length === 0 || total === 0) {
    return (
      <div className="flex h-24 items-center justify-center rounded-xl border border-dashed border-[var(--border-subtle)] text-[11px] text-[var(--muted-foreground)]">
        暂无模型用量数据
      </div>
    );
  }
  return (
    <div className="space-y-2.5">
      <div className="flex h-2.5 w-full overflow-hidden rounded-full bg-[var(--surface-2)]">
        {top.map((m, i) => (
          <div
            key={m.name}
            style={{ width: `${(m.tokens / total) * 100}%`, background: CHART_COLORS[i % CHART_COLORS.length] }}
            title={`${m.name} · ${formatTokenNumber(m.tokens)} tokens`}
          />
        ))}
      </div>
      <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2">
        {top.map((m, i) => (
          <div key={m.name} className="flex items-center justify-between gap-2 text-[11px]">
            <span className="flex min-w-0 items-center gap-1.5 text-[var(--muted-foreground)]">
              <span className="h-2 w-2 shrink-0 rounded-full" style={{ background: CHART_COLORS[i % CHART_COLORS.length] }} />
              <span className="truncate" title={m.name}>{m.name}</span>
            </span>
            <span className="shrink-0 font-medium tabular-nums text-[var(--foreground)]">
              {formatTokenNumber(m.tokens)} <span className="text-[var(--muted-foreground)]">({Math.round((m.tokens / total) * 100)}%)</span>
            </span>
          </div>
        ))}
      </div>
    </div>
  );
};

/**
 * 全站统一持久化外壳（1:1 复刻 agenticos.html 原型）：
 * - 暖珊瑚 + 天蓝 + 青绿弥散光晕背景 + 建筑细点阵
 * - 左侧固定 240px 悬浮毛玻璃栏：品牌标识 → 主导航（含胶囊徽章）→ 最近会话（彩色语义图标）→ 底部三格快捷栏（集成/邮箱/用量）→ 用户信息 + 主题切换
 * - 支持侧栏左右滑动 / 点击胶囊平滑切换至完整可搜索「对话列表」
 * - 顶部悬浮毛玻璃双胶囊顶栏在首页、对话、智能体、作品库、企业后台全站统一常驻
 */
export const AppShell: React.FC = () => {
  const location = useLocation();
  const navigate = useNavigate();
  const [user] = useState(() => getStoredUser());
  // 右上角用户菜单：点击展开「退出登录」
  const [userMenuOpen, setUserMenuOpen] = useState(false);
  const userMenuRef = useRef<HTMLDivElement>(null);
  const [loggingOut, setLoggingOut] = useState(false);

  useEffect(() => {
    if (!userMenuOpen) return;
    const onOutside = (e: MouseEvent) => {
      if (userMenuRef.current && !userMenuRef.current.contains(e.target as Node)) {
        setUserMenuOpen(false);
      }
    };
    document.addEventListener('mousedown', onOutside);
    return () => document.removeEventListener('mousedown', onOutside);
  }, [userMenuOpen]);

  const handleLogout = useCallback(async () => {
    setLoggingOut(true);
    try {
      const { logout } = await import('../../services/authService');
      await logout();
      toast.success('已退出登录');
      navigate('/login', { replace: true });
    } catch {
      toast.error('退出失败，请重试');
      setLoggingOut(false);
    }
  }, [navigate]);
  // 响应式：权限矩阵改动会经 subscribeAuth 通知这里重渲染，
  // 不再停留在挂载时的 canEnterAdmin 快照。
  const showAdmin = useCanEnterAdmin();

  // 直接订阅稳定的 sessions 引用（派生数组需 useMemo，不能在 selector 里 map）
  const storeSessions = useChatStore((s) => s.sessions);
  const setStoreSessions = useChatStore((s) => s.setSessions);
  const agentProfiles = useChatStore((s) => s.agentProfiles);
  const currentSessionId = useChatStore((s) => s.currentSessionId);
  const setCurrentSessionId = useChatStore((s) => s.setCurrentSessionId);
  // 后台导航带：由 AdminDashboard 写入，渲染在快捷跳转右侧（顶栏中间）
  const adminHeader = useAdminHeaderStore((s) => s);
  const showAdminHeader = location.pathname.startsWith('/admin') && Boolean(adminHeader.title);

  // 全站统一保留顶栏与侧栏（含创作画布），侧栏展开/收缩由用户点击 Logo 控制
  const isCanvasRoute = location.pathname.startsWith('/canvas');
  const hideGlobalTopBar = false;

  const [manualCollapsed, setManualCollapsed] = useState<boolean>(false);
  const [mobileOpen, setMobileOpen] = useState<boolean>(false);
  const [activePanel, setActivePanel] = useState<SidebarPanel>(() =>
    location.pathname.startsWith('/chat') ? 'chats' : location.pathname.startsWith('/admin') ? 'admin' : 'nav',
  );
  const [expandedAdminGroups, setExpandedAdminGroups] = useState<string[]>([]);
  const [chatSearch, setChatSearch] = useState('');
  const [loadingSessions, setLoadingSessions] = useState(false);
  const [deletingSessionId, setDeletingSessionId] = useState<string | null>(null);
  // 会话重命名：正在编辑的会话 id + 草稿标题
  const [renamingSessionId, setRenamingSessionId] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState('');
  const [renameSaving, setRenameSaving] = useState(false);

  const [cmdOpen, setCmdOpen] = useState(false);
  const [cmdQuery, setCmdQuery] = useState('');
  const [utilityModal, setUtilityModal] = useState<UtilityModalType>(null);
  // 集成市场：后端只返回「用户已安装智能体所绑定的集成」，这里按需加载展示
  const [marketSystems, setMarketSystems] = useState<IntegrationSystem[]>([]);
  const [marketLoading, setMarketLoading] = useState(false);
  // 集成配置子模态框：展示 credential_template 表单，保存用户级凭据
  const [configTarget, setConfigTarget] = useState<IntegrationSystem | null>(null);
  // 凭据字段来自后台配置的 credential_template.fields
  const [configTemplate, setConfigTemplate] = useState<CredentialField[] | null>(null);
  const [configValues, setConfigValues] = useState<Record<string, string>>({});
  const [configLoading, setConfigLoading] = useState(false);
  const [configSaving, setConfigSaving] = useState(false);
  const [configError, setConfigError] = useState<string | null>(null);
  // 「我的用量」弹窗：按需拉取 /dashboard/my-usage
  const [myUsage, setMyUsage] = useState<MyUsageData | null>(null);
  const [usageLoading, setUsageLoading] = useState(false);
  const [usageError, setUsageError] = useState<string | null>(null);
  // LDAP 登录时邮箱由平台账号统一管理，用户不需要（也不该）单独配 IMAP/SMTP
  const [isLdapMode, setIsLdapMode] = useState(false);
  // 邮箱配置表单（非 LDAP 模式下直接在本弹窗内配置 IMAP/SMTP）
  const [emailForm, setEmailForm] = useState({
    email_address: '',
    password: '',
    imap_host: '',
    imap_port: '993',
    imap_ssl: true,
    smtp_host: '',
    smtp_port: '465',
    smtp_ssl: true,
  });
  const [emailStatusLoading, setEmailStatusLoading] = useState(false);
  const [emailSaving, setEmailSaving] = useState(false);

  useEffect(() => {
    let cancelled = false;
    getLoginMode()
      .then((mode) => {
        if (!cancelled) setIsLdapMode(mode.mode === 'ldap');
      })
      .catch(() => {
        /* 取不到时按本地账号处理，不影响功能 */
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (utilityModal !== 'market') return;
    let cancelled = false;
    setMarketLoading(true);
    listIntegrations()
      .then((data) => {
        if (!cancelled) setMarketSystems(data.items ?? []);
      })
      .catch(() => {
        if (!cancelled) setMarketSystems([]);
      })
      .finally(() => {
        if (!cancelled) setMarketLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [utilityModal]);

  // 用量弹窗打开时按需拉取真实数据（AppShell 未接入 useQuery，用 useEffect + state）
  useEffect(() => {
    if (utilityModal !== 'usage') return;
    let cancelled = false;
    setUsageLoading(true);
    setUsageError(null);
    getMyUsage(14)
      .then((data) => {
        if (!cancelled) setMyUsage(data);
      })
      .catch(() => {
        if (!cancelled) {
          setMyUsage(null);
          setUsageError('用量数据加载失败，请稍后重试');
        }
      })
      .finally(() => {
        if (!cancelled) setUsageLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [utilityModal]);

  // 邮箱弹窗打开时读取已保存状态，回填只读的 host / 地址（密码不回传，留空表示沿用旧密码需谨慎）
  useEffect(() => {
    if (utilityModal !== 'email' || isLdapMode) return;
    let cancelled = false;
    setEmailStatusLoading(true);
    getEmailStatus()
      .then((status) => {
        if (!cancelled && status.configured) {
          setEmailForm((prev) => ({
            ...prev,
            email_address: status.email_address || prev.email_address,
            imap_host: status.imap_host || prev.imap_host,
            smtp_host: status.smtp_host || prev.smtp_host,
          }));
        }
      })
      .catch(() => { /* 状态读取失败不阻断手动配置 */ })
      .finally(() => {
        if (!cancelled) setEmailStatusLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [utilityModal, isLdapMode]);

  // 打开集成配置子模态框：详情接口始终返回最新 credential_template.fields
  const handleOpenConfig = useCallback(async (system: IntegrationSystem) => {
    setConfigTarget(system);
    setConfigTemplate(credentialFieldsOf(system.credential_template));
    setConfigValues({});
    setConfigError(null);
    setConfigLoading(true);
    try {
      const detail = await getIntegration(system.id);
      setConfigTemplate(credentialFieldsOf(detail.credential_template));
    } catch {
      // 详情拉取失败仍用列表里的模板（若为空则提示无法配置）
    } finally {
      setConfigLoading(false);
    }
  }, []);

  // 保存用户级凭据到 /integrations/{id}/connect，成功后刷新列表状态
  const handleSaveConfig = useCallback(async () => {
    if (!configTarget) return;
    setConfigSaving(true);
    setConfigError(null);
    try {
      await connectIntegration(configTarget.id, configValues);
      toast.success(`${configTarget.name} 凭据已保存`);
      setConfigTarget(null);
      // 刷新市场列表，让 has_default_credential / 状态等字段同步
      const data = await listIntegrations();
      setMarketSystems(data.items ?? []);
    } catch (err) {
      const msg = err instanceof Error ? err.message : '保存失败，请重试';
      setConfigError(msg);
    } finally {
      setConfigSaving(false);
    }
  }, [configTarget, configValues]);

  const handleSaveEmail = useCallback(async () => {
    setEmailSaving(true);
    try {
      const result = await saveEmailCredentials({
        email_address: emailForm.email_address.trim(),
        password: emailForm.password,
        imap_host: emailForm.imap_host.trim(),
        imap_port: Number(emailForm.imap_port),
        imap_ssl: emailForm.imap_ssl,
        smtp_host: emailForm.smtp_host.trim(),
        smtp_port: Number(emailForm.smtp_port),
        smtp_ssl: emailForm.smtp_ssl,
      });
      if (result.error) {
        // 展示后端透出的真实原因 + 可操作排查步骤（企业邮箱常见：
        // 未开 IMAP / 需要客户端专用密码 / 登录频繁被限）
        toast.error(result.hint ? `${result.error}｜${result.hint}` : result.error);
        return;
      }
      toast.success(result.message || '邮箱凭据已保存');
      setUtilityModal(null);
    } catch {
      toast.error('保存失败，请检查输入后重试');
    } finally {
      setEmailSaving(false);
    }
  }, [emailForm]);

  const swipeStartRef = useRef<{ x: number; y: number } | null>(null);

  useEffect(() => {
    setMobileOpen(false);
    if (location.pathname.startsWith('/chat')) setActivePanel('chats');
    else if (location.pathname.startsWith('/admin')) setActivePanel('admin');
    else setActivePanel('nav');
  }, [location.pathname]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setCmdOpen((v) => !v);
      } else if (e.key === 'Escape') {
        // 子模态框优先关闭，不影响市场弹窗
        if (configTarget) {
          setConfigTarget(null);
        } else {
          setCmdOpen(false);
          setUtilityModal(null);
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [configTarget]);

  const fetchRecentSessions = useCallback(async () => {
    if (!user) return;
    setLoadingSessions(true);
    try {
      const items = await listSessions();
      if (Array.isArray(items) && items.length > 0) {
        setStoreSessions((prev) => {
          const existingById = new Map(prev.map((s) => [s.id, s]));
          const mapped: Session[] = items
            .filter((item): item is typeof item & { id: string } => typeof item.id === 'string' && item.id.length > 0)
            .map((item) => {
              const existing = existingById.get(item.id);
              if (existing) {
                return { ...existing, title: item.title || existing.title };
              }
              return {
                id: item.id,
                title: item.title || '未命名对话',
                messages: [],
                updatedAt: item.updated_at ? new Date(item.updated_at).getTime() : Date.now(),
                mode: (item.mode as Session['mode']) || 'general',
              };
            });
          return reconcileBackendWithLocal(mapped, prev);
        });
      }
    } catch {
      // Quietly ignore if offline
    } finally {
      setLoadingSessions(false);
    }
  }, [user, setStoreSessions]);

  useEffect(() => {
    if (user && storeSessions.length === 0 && !location.pathname.startsWith('/chat')) {
      void fetchRecentSessions();
    }
  }, [user, storeSessions.length, location.pathname, fetchRecentSessions]);

  const collapsed = manualCollapsed;

  const navItems: NavItem[] = useMemo(
    () =>
      PRIMARY_NAV.map((item) => {
        // 徽标跟随真实数据：会话数 / 可用智能体数（不再写死 5）
        if (item.key === 'chat' && storeSessions.length > 0) {
          return { ...item, badge: String(storeSessions.length) };
        }
        if (item.key === 'agents' && agentProfiles.length > 0) {
          return { ...item, badge: String(agentProfiles.length) };
        }
        return item;
      }),
    [storeSessions.length, agentProfiles.length],
  );

  const filteredSessions = useMemo(() => {
    const q = chatSearch.trim().toLowerCase();
    if (!q) return storeSessions;
    return storeSessions.filter((s) => (s.title || '新对话').toLowerCase().includes(q));
  }, [storeSessions, chatSearch]);

  // 最近会话：渲染全部，由 flex-1 容器 + 底部渐隐决定显示多少，
  // 不再用像素计算硬切条数（之前会切断最后半行、出现难看的滚动条）。
  const recentPreviewSessions = storeSessions.slice(0, 3);

  const cmdMatches = useMemo(() => {
    const q = cmdQuery.trim().toLowerCase();
    const base = navItems.map((n) => ({
      id: `nav-${n.key}`,
      label: `前往：${n.label}`,
      sub: n.path,
      Icon: n.icon,
      run: () => {
        navigate(n.path);
        setCmdOpen(false);
      },
    }));
    if (!q) return base;
    return base.filter((b) => b.label.toLowerCase().includes(q) || b.sub.toLowerCase().includes(q));
  }, [cmdQuery, navItems, navigate]);

  const handleNewChat = () => {
    setCurrentSessionId(null);
    setActivePanel('chats');
    setMobileOpen(false);
    if (!location.pathname.startsWith('/chat')) {
      navigate('/chat');
    }
  };

  const handleSelectSession = (id: string) => {
    // 切换会话只清**标签**，不关侧栏。
    // 关掉侧栏会让用户刚展开的面板莫名消失；真正要解决的是「旧会话的
    // 文档标签跟着走」，那只需清 sidebarTabs（Chat.tsx 也有一份按
    // currentSessionId 的清理，这里提前清一次避免一帧闪烁）。
    if (id !== currentSessionId) {
      useChatStore.setState({ sidebarTabs: [], activeSidebarTabId: null });
    }
    setCurrentSessionId(id);
    setMobileOpen(false);
    if (!location.pathname.startsWith('/chat')) {
      navigate('/chat');
    }
  };

  const handleDeleteSession = (id: string, e: React.MouseEvent) => {
    e.stopPropagation();
    setDeletingSessionId(id);
  };

  const confirmDeleteSession = async () => {
    const id = deletingSessionId;
    if (!id) return;
    setDeletingSessionId(null);
    try {
      await deleteSessionApi(id);
    } catch {
      // Remove locally even if backend session was purely local
    }
    setStoreSessions((prev) => prev.filter((s) => s.id !== id));
    if (currentSessionId === id) {
      setCurrentSessionId(null);
    }
    toast.success('已删除对话');
  };

  /** 进入重命名编辑态（阻止冒泡，避免同时触发"选中会话"）。 */
  const handleStartRename = (id: string, currentTitle: string, e: React.MouseEvent) => {
    e.stopPropagation();
    setRenamingSessionId(id);
    setRenameDraft(currentTitle);
  };

  /** 提交重命名：成功后同步内存列表，标题立即生效（无需刷新）。 */
  const handleCommitRename = async (id: string) => {
    const title = renameDraft.trim();
    if (!title || renameSaving) {
      setRenamingSessionId(null);
      return;
    }
    setRenameSaving(true);
    try {
      const res = await renameSession(id, title);
      setStoreSessions((prev) =>
        prev.map((s) => (s.id === id ? { ...s, title: res.title ?? title } : s)),
      );
      toast.success('已重命名');
      setRenamingSessionId(null);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '重命名失败');
    } finally {
      setRenameSaving(false);
    }
  };

  const onSidebarPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if ((e.target as HTMLElement).closest('input, textarea')) return;
    swipeStartRef.current = { x: e.clientX, y: e.clientY };
  };

  const onSidebarPointerUp = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!swipeStartRef.current) return;
    const dx = e.clientX - swipeStartRef.current.x;
    const dy = e.clientY - swipeStartRef.current.y;
    swipeStartRef.current = null;
    if (Math.abs(dx) > 48 && Math.abs(dx) > Math.abs(dy) * 1.4) {
      const order: SidebarPanel[] = ['nav', 'chats', 'admin'];
      const idx = order.indexOf(activePanel);
      const next = dx < 0 ? Math.min(idx + 1, order.length - 1) : Math.max(idx - 1, 0);
      setActivePanel(order[next]);
    }
  };

  const roleDisplay = useMemo(() => {
    if (!user) return '访客 · guest';
    const role = (user as { role?: string }).role;
    if (role === 'superadmin') return '超级管理员 · superadmin';
    if (role === 'admin') return '管理员 · admin';
    if (role === 'operator') return '运营 · operator';
    if (role === 'auditor') return '审计员 · auditor';
    return user.email || '普通用户 · user';
  }, [user]);

  const renderSlidingSidebarBody = (compact: boolean) => {
    if (compact) {
      return (
        <div className="flex flex-1 flex-col gap-1 overflow-y-auto">
          {navItems.map((item) => {
            const Icon = item.icon;
            const active = item.match(location.pathname);
            return (
              <button
                key={item.key}
                type="button"
                onClick={() => navigate(item.path)}
                title={item.label}
                aria-current={active ? 'page' : undefined}
                className={cn('aos-nav-item !justify-center !px-0', active && 'active')}
              >
                <Icon size={17} />
              </button>
            );
          })}
        </div>
      );
    }

    return (
      <div className="flex min-h-0 flex-1 flex-col">
        {/* 滑动切换轨道（支持手势左滑/右滑与点击按钮平滑切换主导航 ⇄ 全部对话） */}
        <div
          onPointerDown={onSidebarPointerDown}
          onPointerUp={onSidebarPointerUp}
          className="relative min-h-0 flex-1 overflow-hidden"
        >
          <motion.div
            animate={{
              x: activePanel === 'nav' ? '0%' : activePanel === 'chats' ? '-33.333%' : '-66.666%',
            }}
            transition={{ duration: 0.32, ease: [0.22, 1, 0.36, 1] }}
            className="flex h-full w-[300%]"
          >
            {/* 面板 1：主导航 + 分割线 + 最近会话（1:1 复刻原型截图左侧栏） */}
            <div className="flex h-full w-1/3 shrink-0 flex-col gap-3 overflow-hidden pr-0.5">
              <nav className="flex shrink-0 flex-col gap-1" aria-label="主导航">
                {navItems.map((item) => (
                  <PrefetchNavButton
                    key={item.key}
                    path={item.path}
                    label={item.label}
                    badge={item.badge}
                    Icon={item.icon}
                    active={item.match(location.pathname)}
                    onClick={() => {
                      // 点主导航任何项都滑回对应面板，避免停留在后台面板回不来
                      setActivePanel(item.key === 'chat' ? 'chats' : 'nav');
                      navigate(item.path);
                    }}
                  />
                ))}
              </nav>

              <div className="h-px w-full bg-[var(--border-subtle)]" />

              {/* 最近会话区（点击标题右侧可平滑滑入完整对话列表） */}
              <div className="aos-recent-list flex min-h-0 flex-1 flex-col gap-1 overflow-hidden">
                <div className="flex shrink-0 items-center justify-between px-2.5 pb-1 text-[11px] font-medium text-[var(--muted-foreground)]">
                  <span>最近会话</span>
                  <button
                    type="button"
                    onClick={() => setActivePanel('chats')}
                    className="inline-flex items-center gap-1 bg-transparent border-0 p-0 text-[10.5px] font-medium text-emerald-600 hover:underline dark:text-emerald-400 cursor-pointer"
                  >
                    <span className="h-1.5 w-1.5 rounded-full bg-emerald-500 aos-pulse-dot" />
                    <span>全部对话</span>
                    <ChevronRight size={11} />
                  </button>
                </div>

                {recentPreviewSessions.length > 0 ? (
                  recentPreviewSessions.map((session) => {
                    const { toneClass, Icon: ModeIcon } = getSessionTone(agentProfiles.find((a) => a.id === session.agentProfileId || a.slug === session.agentProfileSlug)?.avatar || session.agentProfileSlug || session.mode);
                    const isCurrent =
                      location.pathname.startsWith('/chat') && currentSessionId === session.id;
                    return (
                      <PrefetchSessionButton
                        key={session.id}
                        sessionId={session.id}
                        title={session.title || '未命名对话'}
                        isCurrent={isCurrent}
                        onClick={() => handleSelectSession(session.id)}
                        onRename={() => {
                          // 最近会话区空间小，双击后滑到完整列表并在那里编辑
                          setActivePanel('chats');
                          setRenamingSessionId(session.id);
                          setRenameDraft(session.title || '新对话');
                        }}
                        icon={
                          <span className={cn('aos-icon-badge mt-0.5 h-6 w-6 shrink-0 !rounded-lg', toneClass)}>
                            <ModeIcon size={13} />
                          </span>
                        }
                      />
                    );
                  })
                ) : (
                  <button
                    type="button"
                    onClick={handleNewChat}
                    className="aos-nav-item !py-2 !text-[12.5px]"
                  >
                    <span className="aos-icon-badge aos-tone-amber h-6 w-6 !rounded-lg">
                      <Plus size={13} />
                    </span>
                    <span className="flex-1 truncate">开启第一个智能体对话</span>
                  </button>
                )}
              </div>
            </div>

            {/* 面板 2：完整对话列表（带新建、搜索与删除，支持右滑返回主导航） */}
            <div className="flex h-full w-1/3 shrink-0 flex-col pl-1">
              <div className="mb-2 flex items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => setActivePanel('nav')}
                  title="返回主导航"
                  className="flex h-8 w-8 shrink-0 items-center justify-center rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-1)] text-[var(--muted-foreground)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--foreground)] cursor-pointer"
                >
                  <ChevronLeft size={15} />
                </button>
                <button
                  type="button"
                  onClick={handleNewChat}
                  className="aos-cta-pill h-8 flex-1 !rounded-xl !text-xs"
                >
                  <Plus size={14} />
                  新建对话
                </button>
              </div>

              <div className="relative mb-2.5">
                <Search
                  size={13}
                  className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[var(--muted-foreground)]"
                />
                <input
                  type="search"
                  value={chatSearch}
                  onChange={(e) => setChatSearch(e.target.value)}
                  placeholder="搜索历史对话..."
                  aria-label="搜索历史对话"
                  className="h-8 w-full rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-1)] pl-8 pr-2.5 text-xs text-[var(--foreground)] outline-none transition-colors placeholder:text-[var(--muted-foreground)] focus:border-[var(--border-strong)]"
                />
              </div>

              <div className="flex min-h-0 flex-1 flex-col gap-1 overflow-y-auto pr-0.5">
                {!user ? (
                  <div className="flex flex-1 flex-col items-center justify-center gap-2 px-3 text-center">
                    <p className="text-xs text-[var(--muted-foreground)]">登录后可同步与查看历史对话</p>
                    <button
                      type="button"
                      onClick={() => navigate('/login')}
                      className="aos-cta-pill !py-1.5 !px-3.5 !text-xs"
                    >
                      立即登录
                    </button>
                  </div>
                ) : loadingSessions && filteredSessions.length === 0 ? (
                  <div className="flex items-center justify-center gap-2 py-8 text-xs text-[var(--muted-foreground)]">
                    <Loader2 size={14} className="animate-spin" />
                    加载对话中...
                  </div>
                ) : filteredSessions.length === 0 ? (
                  <div className="flex flex-1 flex-col items-center justify-center gap-1.5 px-3 py-8 text-center">
                    <MessageSquare size={18} className="text-[var(--muted-foreground)]/60" />
                    <p className="text-xs text-[var(--muted-foreground)]">
                      {chatSearch ? '没有匹配的对话' : '还没有历史对话'}
                    </p>
                  </div>
                ) : (
                  filteredSessions.map((session) => {
                    const isCurrent =
                      location.pathname.startsWith('/chat') && currentSessionId === session.id;
                    const { toneClass, Icon: ModeIcon } = getSessionTone(agentProfiles.find((a) => a.id === session.agentProfileId || a.slug === session.agentProfileSlug)?.avatar || session.agentProfileSlug || session.mode);
                    return (
                      <div
                        key={session.id}
                        role="button"
                        tabIndex={0}
                        onClick={() => handleSelectSession(session.id)}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter' || e.key === ' ') {
                            e.preventDefault();
                            handleSelectSession(session.id);
                          }
                        }}
                        className={cn(
                          'group flex items-center justify-between gap-2 rounded-xl px-2 py-2 text-left text-[12.5px] transition-all cursor-pointer',
                          isCurrent
                            ? 'bg-[var(--primary)] font-semibold text-[var(--primary-foreground)] shadow-sm'
                            : 'text-[var(--foreground)]/85 hover:bg-[var(--surface-2)]',
                        )}
                      >
                        <span className="flex min-w-0 flex-1 items-center gap-2">
                          <span
                            className={cn(
                              'flex h-6 w-6 shrink-0 items-center justify-center rounded-lg',
                              isCurrent ? 'bg-[var(--surface-1)]/15 text-current' : toneClass,
                            )}
                          >
                            <ModeIcon size={13} />
                          </span>
                          {renamingSessionId === session.id ? (
                            <input
                              autoFocus
                              value={renameDraft}
                              onChange={(e) => setRenameDraft(e.target.value)}
                              onClick={(e) => e.stopPropagation()}
                              onKeyDown={(e) => {
                                e.stopPropagation();
                                if (e.key === 'Enter') {
                                  e.preventDefault();
                                  void handleCommitRename(session.id);
                                } else if (e.key === 'Escape') {
                                  e.preventDefault();
                                  setRenamingSessionId(null);
                                }
                              }}
                              onBlur={() => void handleCommitRename(session.id)}
                              maxLength={120}
                              aria-label="会话标题"
                              className="min-w-0 flex-1 rounded-md border border-[var(--border-strong)] bg-[var(--surface-1)] px-1.5 py-0.5 text-[12.5px] text-[var(--foreground)] outline-none focus:ring-2 focus:ring-[var(--ring-halo)]"
                            />
                          ) : (
                            <span className="truncate">{session.title || '新对话'}</span>
                          )}
                        </span>
                        <button
                          type="button"
                          onClick={(e) => handleStartRename(session.id, session.title || '新对话', e)}
                          title="重命名"
                          aria-label="重命名对话"
                          className="shrink-0 rounded-lg p-1 opacity-0 transition-opacity hover:bg-[var(--surface-3)] group-hover:opacity-100 focus-visible:opacity-100"
                        >
                          <Pencil size={13} />
                        </button>
                        <button
                          type="button"
                          onClick={(e) => handleDeleteSession(session.id, e)}
                          title="删除对话"
                          aria-label="删除对话"
                          className="shrink-0 rounded-lg p-1 opacity-0 transition-opacity hover:bg-rose-500/20 hover:text-rose-500 group-hover:opacity-100 focus-visible:opacity-100"
                        >
                          <Trash2 size={12} />
                        </button>
                      </div>
                    );
                  })
                )}
              </div>
            </div>

            {/* 面板 3：企业后台功能导航（与主侧栏同风格，左上角可返回主导航） */}
            <div className="flex h-full w-1/3 shrink-0 flex-col gap-3 overflow-hidden pl-1">
              <div className="flex items-center gap-2 px-1.5 pt-1">
                <button
                  type="button"
                  onClick={() => setActivePanel('nav')}
                  aria-label="返回主导航"
                  title="返回主导航"
                  className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-[var(--muted-foreground)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--foreground)]"
                >
                  <ArrowLeft size={16} />
                </button>
                <span className="text-[13px] font-semibold text-[var(--foreground)]">企业后台</span>
              </div>
              <div className="flex min-h-0 flex-1 flex-col gap-1.5 overflow-y-auto pr-0.5">
                {ADMIN_NAV_GROUPS.map((group) => {
                  // 与后台功能卡片保持一致：两边都按 capability 过滤，只显示当前账户有权限的项
                  const allowed = group.items.filter((it) => canAccessAdminTab(it.tab));
                  if (allowed.length === 0) return null;
                  const expanded = expandedAdminGroups.includes(group.key);
                  const GroupIcon = group.icon;
                  return (
                    <div key={group.key} className="flex flex-col gap-0.5">
                      <button
                        type="button"
                        onClick={() =>
                          // 手风琴：展开当前组，其余收缩；再点当前组则全部收起
                          setExpandedAdminGroups((prev) =>
                            prev.includes(group.key) && prev.length === 1 ? [] : [group.key],
                          )
                        }
                        className="aos-nav-item justify-between !text-[12.5px] font-semibold"
                      >
                        <span className="flex items-center gap-2.5 truncate">
                          <GroupIcon size={16} className="shrink-0" />
                          <span className="truncate">{group.label}</span>
                        </span>
                        <span className="flex items-center gap-1.5">
                          <span className="aos-nav-badge rounded-full px-1.5 py-0.5 text-[10.5px] font-medium tabular-nums">{allowed.length}</span>
                          <ChevronRight size={12} className={cn('shrink-0 transition-transform', expanded && 'rotate-90')} />
                        </span>
                      </button>
                      {expanded && (
                        <div className="ml-3 flex flex-col gap-0.5 border-l border-[var(--border-subtle)] pl-1.5">
                          {allowed.map((item) => {
                            const ItemIcon = item.icon;
                            const active = location.hash.replace('#', '') === item.tab;
                            return (
                              <button
                                key={item.tab}
                                type="button"
                                onClick={() => {
                                  if (!location.pathname.startsWith('/admin')) navigate('/admin');
                                  window.location.hash = item.tab;
                                }}
                                className={cn(
                                  'aos-nav-item !py-1.5 !text-[12px]',
                                  active && 'active',
                                )}
                              >
                                <span className="flex items-center gap-2.5 truncate">
                                  <ItemIcon size={14} className="shrink-0" />
                                  <span className="truncate">{item.label}</span>
                                </span>
                              </button>
                            );
                          })}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          </motion.div>
        </div>

        {/* 底部切换指示胶囊（轻巧不抢主导航视觉） */}
        <div className="mt-2 flex items-center justify-center gap-1.5 pt-1">
          <button
            type="button"
            onClick={() => setActivePanel('nav')}
            aria-label="主导航面板"
            className={cn(
              'h-1.5 rounded-full transition-all cursor-pointer border-0 p-0',
              activePanel === 'nav' ? 'w-5 bg-[var(--primary)]' : 'w-1.5 bg-[var(--border-strong)]',
            )}
          />
          <button
            type="button"
            onClick={() => setActivePanel('chats')}
            aria-label="对话列表面板"
            className={cn(
              'h-1.5 rounded-full transition-all cursor-pointer border-0 p-0',
              activePanel === 'chats' ? 'w-5 bg-[var(--primary)]' : 'w-1.5 bg-[var(--border-strong)]',
            )}
          />
          {showAdmin && (
            <button
              type="button"
              onClick={() => setActivePanel('admin')}
              aria-label="后台功能面板"
              className={cn(
                'h-1.5 rounded-full transition-all cursor-pointer border-0 p-0',
                activePanel === 'admin' ? 'w-5 bg-[var(--primary)]' : 'w-1.5 bg-[var(--border-strong)]',
              )}
            />
          )}
        </div>
      </div>
    );
  };

  const renderBottomDock = (compact: boolean) => (
    <div className="mt-2 flex flex-col gap-2 border-t border-[var(--border-subtle)] pt-3">
      {!compact && (
        <div className="grid grid-cols-3 gap-1.5">
          <button
            type="button"
            onClick={() => setUtilityModal('market')}
            title="集成市场"
            className="flex flex-col items-center justify-center gap-1 rounded-xl border border-transparent bg-[var(--surface-2)] py-2 text-[var(--muted-foreground)] transition-all hover:border-[var(--border-subtle)] hover:bg-[var(--surface-3)] hover:text-[var(--foreground)] active:scale-95 cursor-pointer"
          >
            <Plug size={14} style={{ color: '#0D9488' }} />
            <span className="text-[10.5px] font-medium">集成</span>
          </button>
          <button
            type="button"
            onClick={() => setUtilityModal('email')}
            title="邮箱设置"
            className="flex flex-col items-center justify-center gap-1 rounded-xl border border-transparent bg-[var(--surface-2)] py-2 text-[var(--muted-foreground)] transition-all hover:border-[var(--border-subtle)] hover:bg-[var(--surface-3)] hover:text-[var(--foreground)] active:scale-95 cursor-pointer"
          >
            <Mail size={14} style={{ color: '#0284C7' }} />
            <span className="text-[10.5px] font-medium">邮箱</span>
          </button>
          <button
            type="button"
            onClick={() => setUtilityModal('usage')}
            title="我的用量"
            className="flex flex-col items-center justify-center gap-1 rounded-xl border border-transparent bg-[var(--surface-2)] py-2 text-[var(--muted-foreground)] transition-all hover:border-[var(--border-subtle)] hover:bg-[var(--surface-3)] hover:text-[var(--foreground)] active:scale-95 cursor-pointer"
          >
            <BarChart2 size={14} style={{ color: '#059669' }} />
            <span className="text-[10.5px] font-medium">用量</span>
          </button>
        </div>
      )}

      {compact && !isCanvasRoute && (
        <button
          type="button"
          onClick={() => setManualCollapsed(false)}
          aria-label="展开侧栏"
          className="mx-auto flex h-9 w-9 items-center justify-center rounded-xl text-[var(--muted-foreground)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--foreground)] cursor-pointer"
        >
          <PanelLeftOpen size={16} />
        </button>
      )}

    </div>
  );

  return (
    <div className="relative flex h-screen w-screen overflow-hidden bg-[var(--background)] p-2.5 text-[var(--foreground)] font-sans sm:p-3 gap-3">
      {/* 全站共享弥散光晕（暖珊瑚 + 天蓝 + 青绿）与细点阵 */}
      <div className="aos-ambient-bg" aria-hidden="true" />
      <div className="aos-ambient-dots" aria-hidden="true" />

      {/* 移动端抽屉 */}
      {mobileOpen && (
        <div className="fixed inset-0 z-50 flex lg:hidden">
          <div
            className="fixed inset-0 bg-black/30 backdrop-blur-xs"
            onClick={() => setMobileOpen(false)}
          />
          <aside className="aos-glass-rail relative z-10 m-3 flex w-[248px] flex-col justify-between rounded-2xl p-3">
            <div className="flex min-h-0 flex-1 flex-col gap-3.5">
              <div className="flex items-center justify-between px-1.5 pt-1">
                <button
                  type="button"
                  onClick={() => { navigate('/'); setMobileOpen(false); }}
                  className="bg-transparent border-0 p-0 cursor-pointer"
                >
                  <Logo className="gap-2" iconSize={26} />
                </button>
                <button
                  type="button"
                  onClick={() => setMobileOpen(false)}
                  aria-label="关闭导航"
                  className="flex h-7 w-7 items-center justify-center rounded-lg text-[var(--muted-foreground)] hover:bg-[var(--surface-2)] hover:text-[var(--foreground)]"
                >
                  <X size={16} />
                </button>
              </div>
              {renderSlidingSidebarBody(false)}
            </div>
            {renderBottomDock(false)}
          </aside>
        </div>
      )}

      {/* 桌面端持久化左侧悬浮毛玻璃栏（240px rounded-2xl，与原型一致） */}
      <aside
        className={cn(
          'aos-glass-rail relative z-30 hidden h-full shrink-0 flex-col justify-between rounded-2xl p-3 transition-[width] duration-300 ease-out lg:flex',
          collapsed ? 'w-[72px]' : 'w-[240px]',
        )}
      >
        <div className="flex min-h-0 flex-1 flex-col gap-3.5">
          <div className={cn('flex items-center px-1.5 pt-1', collapsed ? 'justify-center' : 'justify-between')}>
            <button
              type="button"
              onClick={() => {
                setActivePanel('nav');
                // 点击 Logo 在任何页面（含创作画布）都展开/收缩侧栏
                setManualCollapsed((v) => !v);
              }}
              className="bg-transparent border-0 p-0 cursor-pointer"
              aria-label={collapsed ? '展开侧栏' : '收起侧栏'}
              title={collapsed ? '展开侧栏' : '收起侧栏'}
            >
              <Logo className="gap-2" iconSize={26} showText={!collapsed} />
            </button>
          </div>

          {renderSlidingSidebarBody(collapsed)}
        </div>

        {renderBottomDock(collapsed)}
      </aside>

      {/* 右侧主列：原型统一悬浮顶栏 + 独立滚动工作区 */}
      <div className="relative z-10 flex min-w-0 flex-1 flex-col overflow-hidden">
        {!hideGlobalTopBar && (
          <header className="z-30 flex shrink-0 items-center justify-between gap-2 px-1 pb-2 sm:px-3">
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => setMobileOpen(true)}
                aria-label="打开导航"
                className="aos-top-pill flex h-9 w-9 items-center justify-center rounded-full text-[var(--foreground)] lg:hidden cursor-pointer"
              >
                <Menu size={16} />
              </button>
              <button
                type="button"
                onClick={() => setCmdOpen(true)}
                className="aos-top-pill hidden items-center gap-2 rounded-full px-3.5 py-1.5 text-xs text-[var(--muted-foreground)] transition-colors hover:text-[var(--foreground)] sm:inline-flex cursor-pointer"
              >
                <Search size={13} />
                <span>快捷跳转</span>
                <kbd className="rounded bg-[var(--surface-2)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--foreground)]/70">
                  ⌘K
                </kbd>
              </button>
            </div>

            {/* 后台导航带：紧随快捷跳转右侧，进入子模块时显示「返回 + 标题 + 权限点」 */}
            {showAdminHeader && (
              <div className="aos-top-pill flex min-w-0 items-center gap-2 rounded-full px-2.5 py-1.5 text-xs sm:px-3">
                <button
                  type="button"
                  onClick={() => adminHeader.onBack?.()}
                  className="flex shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-[11px] text-[var(--muted-foreground)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--foreground)]"
                >
                  <ArrowLeft size={13} />
                  <span className="hidden sm:inline">返回</span>
                </button>
                <span className="truncate text-[12px] font-semibold text-[var(--foreground)]">{adminHeader.title}</span>
                {adminHeader.cap && (
                  <span className="hidden shrink-0 rounded-full bg-[var(--surface-2)] px-2 py-0.5 font-mono text-[10px] text-[var(--muted-foreground)] md:inline">
                    {adminHeader.cap}
                  </span>
                )}
              </div>
            )}

            <div className="aos-top-pill flex items-center gap-2 rounded-full px-2.5 py-1.5 text-xs sm:px-3">
              {user ? (
                <>
                  {/* 用户信息（原左下角）移到右上角：头像 + 姓名/角色邮箱；点击展开退出菜单 */}
                  <div className="relative hidden sm:block" ref={userMenuRef}>
                    <button
                      type="button"
                      onClick={() => setUserMenuOpen((v) => !v)}
                      aria-label="打开用户菜单"
                      aria-expanded={userMenuOpen}
                      className="flex items-center gap-2 rounded-full bg-[var(--surface-2)] py-1 pl-1 pr-2.5 transition-colors hover:bg-[var(--surface-3)]"
                      title={roleDisplay}
                    >
                      <span
                        className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-[11px] font-bold text-white"
                        style={{ background: 'linear-gradient(135deg, #27272A, #121316)' }}
                      >
                        {(user.name || user.email || 'X').slice(0, 1).toUpperCase()}
                      </span>
                      <span className="flex min-w-0 flex-col leading-tight text-left">
                        <span className="truncate text-[11.5px] font-semibold text-[var(--foreground)]">{user.name || '工作台'}</span>
                        <span className="max-w-[140px] truncate text-[10px] text-[var(--muted-foreground)]">{roleDisplay}</span>
                      </span>
                      <ChevronDown size={12} className={cn('shrink-0 text-[var(--muted-foreground)] transition-transform', userMenuOpen && 'rotate-180')} />
                    </button>
                    {userMenuOpen && (
                      <div className="absolute right-0 top-full z-50 mt-2 w-56 overflow-hidden rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-1)] p-1.5 shadow-2xl">
                        <div className="border-b border-[var(--border-subtle)] px-2.5 py-2">
                          <p className="truncate text-xs font-semibold text-[var(--foreground)]">{user.name || '工作台'}</p>
                          <p className="truncate text-[10.5px] text-[var(--muted-foreground)]">{user.email}</p>
                        </div>
                        <button
                          type="button"
                          onClick={() => void handleLogout()}
                          disabled={loggingOut}
                          className="mt-1 flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-xs font-medium text-[var(--foreground)] transition-colors hover:bg-[var(--surface-2)] disabled:opacity-60"
                        >
                          <LogOut size={14} className="shrink-0 text-[var(--muted-foreground)]" />
                          {loggingOut ? '退出中…' : '退出登录'}
                        </button>
                      </div>
                    )}
                  </div>
                  <ThemeToggle />
                  <span className="opacity-30">|</span>
                  <button
                    type="button"
                    onClick={() => navigate('/chat')}
                    className="rounded-full px-2.5 py-1 font-medium text-[var(--muted-foreground)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--foreground)] cursor-pointer"
                  >
                    对话
                  </button>
                  {showAdmin && (
                    <button
                      type="button"
                      onClick={() => {
                        if (!location.pathname.startsWith('/admin')) navigate('/admin');
                        setActivePanel('admin');
                        setExpandedAdminGroups((prev) => prev.length ? prev : [ADMIN_NAV_GROUPS[0].key]);
                      }}
                      className="aos-cta-pill !py-1 !px-3.5 !text-[11.5px]"
                    >
                      企业后台
                    </button>
                  )}
                </>
              ) : (
                <>
                  <ThemeToggle />
                  <span className="opacity-30">|</span>
                  <button
                    type="button"
                    onClick={() => navigate('/login')}
                    className="rounded-full px-2.5 py-1 font-medium text-[var(--muted-foreground)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--foreground)] cursor-pointer"
                  >
                    登录
                  </button>
                  <button
                    type="button"
                    onClick={() => navigate('/signup')}
                    className="aos-cta-pill !py-1 !px-3.5 !text-[11.5px]"
                  >
                    注册
                  </button>
                </>
              )}
            </div>
          </header>
        )}

        {/* 子路由主视口 */}
        <div className="relative flex min-h-0 flex-1 flex-col overflow-hidden">
          <Outlet />
        </div>
      </div>

      {/* ⌘K 快捷跳转命令面板 */}
      <AnimatePresence>
        {cmdOpen && (
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            onClick={() => setCmdOpen(false)}
            className="fixed inset-0 z-50 flex items-start justify-center bg-black/35 px-4 pt-[14vh] backdrop-blur-xs"
          >
            <motion.div
              role="dialog"
              aria-modal="true"
              aria-label="快捷跳转命令面板"
              initial={{ opacity: 0, scale: 0.96, y: 10 }}
              animate={{ opacity: 1, scale: 1, y: 0 }}
              exit={{ opacity: 0, scale: 0.96, y: 8 }}
              transition={{ duration: 0.2, ease: [0.22, 1, 0.36, 1] }}
              onClick={(e) => e.stopPropagation()}
              className="aos-glass-rail w-full max-w-lg overflow-hidden rounded-2xl p-2 shadow-2xl"
            >
              <div className="flex items-center gap-2 border-b border-[var(--border-subtle)] px-3 py-2.5">
                <Search size={15} className="text-[var(--muted-foreground)]" aria-hidden="true" />
                <input
                  autoFocus
                  type="text"
                  aria-label="搜索页面与功能"
                  value={cmdQuery}
                  onChange={(e) => setCmdQuery(e.target.value)}
                  placeholder="跳转页面、搜索功能..."
                  className="flex-1 bg-transparent text-sm text-[var(--foreground)] outline-none placeholder:text-[var(--muted-foreground)]"
                />
                <kbd className="rounded bg-[var(--surface-2)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--muted-foreground)]">
                  ESC
                </kbd>
              </div>
              <div className="mt-1.5 flex max-h-72 flex-col gap-0.5 overflow-y-auto">
                {cmdMatches.map((item) => {
                  const Icon = item.Icon;
                  return (
                    <button
                      key={item.id}
                      type="button"
                      onClick={item.run}
                      className="flex items-center justify-between rounded-xl px-3 py-2.5 text-left text-xs font-medium text-[var(--foreground)] transition-colors hover:bg-[var(--surface-2)] cursor-pointer"
                    >
                      <span className="flex items-center gap-2.5">
                        <Icon size={15} className="text-[var(--muted-foreground)]" />
                        <span>{item.label}</span>
                      </span>
                      <span className="rounded-full bg-[var(--surface-2)] px-2 py-0.5 font-mono text-[10.5px] text-[var(--muted-foreground)]">
                        {item.sub}
                      </span>
                    </button>
                  );
                })}
              </div>
            </motion.div>
          </motion.div>
        )}
      </AnimatePresence>

      {/* 底部三格快捷弹窗（集成市场 / 邮箱设置 / 我的用量） */}
      <AnimatePresence>
        {utilityModal && (
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            onClick={() => setUtilityModal(null)}
            className="fixed inset-0 z-50 flex items-center justify-center bg-black/35 p-4 backdrop-blur-xs"
          >
            <motion.div
              role="dialog"
              aria-modal="true"
              aria-labelledby="utility-modal-title"
              initial={{ opacity: 0, scale: 0.96, y: 12 }}
              animate={{ opacity: 1, scale: 1, y: 0 }}
              exit={{ opacity: 0, scale: 0.96, y: 8 }}
              onClick={(e) => e.stopPropagation()}
              className={cn(
                'aos-glass-surface w-full space-y-4 rounded-2xl p-5 shadow-2xl',
                // 用量弹窗需要容纳 KPI + 两张图表，单独加宽；其它弹窗保持原宽度
                utilityModal === 'usage' ? 'max-w-2xl' : 'max-w-lg',
              )}
            >
              <div className="flex items-center justify-between">
                <h3 id="utility-modal-title" className="text-[15px] font-semibold text-[var(--foreground)]">
                  {utilityModal === 'market'
                    ? '集成市场与 MCP 工具'
                    : utilityModal === 'email'
                      ? '个人邮箱设置 (IMAP / SMTP)'
                      : '我的用量与每日配额'}
                </h3>
                <button
                  type="button"
                  aria-label="关闭弹窗"
                  onClick={() => setUtilityModal(null)}
                  className="flex h-7 w-7 items-center justify-center rounded-lg bg-[var(--surface-2)] text-[var(--muted-foreground)] hover:text-[var(--foreground)] cursor-pointer"
                >
                  <X size={15} />
                </button>
              </div>

              {utilityModal === 'market' && (
                <div className="space-y-2 text-xs">
                  {marketLoading ? (
                    <div className="flex items-center justify-center gap-2 rounded-xl border border-[var(--border-subtle)] p-6 text-[var(--muted-foreground)]">
                      <Loader2 size={14} className="animate-spin" /> 加载中…
                    </div>
                  ) : marketSystems.length === 0 ? (
                    <div className="rounded-xl border border-dashed border-[var(--border-medium)] p-6 text-center text-[var(--muted-foreground)]">
                      暂无可用集成。安装带有集成能力的智能体后，这里会显示对应集成。
                    </div>
                  ) : (
                    marketSystems.map((sys) => (
                      <div key={sys.id} className="flex items-center justify-between rounded-xl border border-[var(--border-subtle)] p-3">
                        <div className="flex min-w-0 items-center gap-2.5">
                          <span className="aos-icon-badge aos-tone-slate h-8 w-8 shrink-0 !rounded-lg">
                            <Webhook size={15} />
                          </span>
                          <div className="min-w-0">
                            <div className="truncate font-medium text-[var(--foreground)]">{sys.name}</div>
                            <div className="truncate text-[11px] text-[var(--muted-foreground)]">
                              {sys.description || '由已安装智能体提供的集成能力'}
                            </div>
                          </div>
                        </div>
                        <button
                          type="button"
                          onClick={() => void handleOpenConfig(sys)}
                          className="aos-pill-btn !py-1 !px-2.5"
                        >
                          配置
                        </button>
                      </div>
                    ))
                  )}
                </div>
              )}

              {utilityModal === 'email' && (
                <div className="space-y-3 text-xs">
                  {isLdapMode ? (
                    <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-2)] p-4 text-[var(--muted-foreground)]">
                      当前使用平台账号（LDAP）登录，邮箱由平台统一管理，无需单独配置 IMAP / SMTP。
                    </div>
                  ) : (
                    <>
                      <div className="space-y-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-2)] p-3.5 font-mono text-[11.5px] text-[var(--foreground)]">
                        <div>IMAP: TLS 加密连接 · 读取与智能检索</div>
                        <div>SMTP: TLS 加密发送 · 发送前强制人工审批</div>
                      </div>
                      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                        <label className="flex flex-col gap-1.5">
                          <span className="font-medium text-[var(--muted-foreground)]">邮箱地址</span>
                          <Input
                            type="email"
                            value={emailForm.email_address}
                            onChange={(e) => {
                              const address = e.target.value;
                              setEmailForm((f) => {
                                // 自动识别服务商并填好主机/端口：用户只填地址和授权码，
                                // 不必知道 imap.qq.com 与 imap.exmail.qq.com 的区别。
                                const p = detectEmailProvider(address);
                                if (!p) return { ...f, email_address: address };
                                return {
                                  ...f,
                                  email_address: address,
                                  imap_host: p.imap_host || f.imap_host,
                                  imap_port: p.imap_port,
                                  smtp_host: p.smtp_host || f.smtp_host,
                                  smtp_port: p.smtp_port,
                                  // 587 是 STARTTLS 端口，不能用 SSL 直连
                                  smtp_ssl: p.smtp_port !== '587',
                                };
                              });
                            }}
                            placeholder="you@example.com"
                            className="!h-9 !text-xs"
                          />
                        </label>
                        <label className="flex flex-col gap-1.5">
                          <span className="font-medium text-[var(--muted-foreground)]">密码 / 授权码</span>
                          <Input
                            type="password"
                            value={emailForm.password}
                            onChange={(e) => setEmailForm((f) => ({ ...f, password: e.target.value }))}
                            placeholder="QQ/163 等需填「授权码」，不是登录密码"
                            className="!h-9 !text-xs"
                          />
                        </label>
                        <label className="flex flex-col gap-1.5">
                          <span className="font-medium text-[var(--muted-foreground)]">IMAP 主机</span>
                          <Input
                            value={emailForm.imap_host}
                            onChange={(e) => setEmailForm((f) => ({ ...f, imap_host: e.target.value }))}
                            className="!h-9 !text-xs"
                          />
                        </label>
                        <label className="flex flex-col gap-1.5">
                          <span className="font-medium text-[var(--muted-foreground)]">IMAP 端口</span>
                          <Input
                            type="number"
                            value={emailForm.imap_port}
                            onChange={(e) => setEmailForm((f) => ({ ...f, imap_port: e.target.value }))}
                            className="!h-9 !text-xs"
                          />
                        </label>
                        <label className="flex flex-col gap-1.5">
                          <span className="font-medium text-[var(--muted-foreground)]">SMTP 主机</span>
                          <Input
                            value={emailForm.smtp_host}
                            onChange={(e) => setEmailForm((f) => ({ ...f, smtp_host: e.target.value }))}
                            className="!h-9 !text-xs"
                          />
                        </label>
                        <label className="flex flex-col gap-1.5">
                          <span className="font-medium text-[var(--muted-foreground)]">SMTP 端口</span>
                          <Input
                            type="number"
                            value={emailForm.smtp_port}
                            onChange={(e) => setEmailForm((f) => ({ ...f, smtp_port: e.target.value }))}
                            className="!h-9 !text-xs"
                          />
                        </label>
                        <label className="flex items-center gap-2 text-[var(--foreground)]">
                          <input
                            type="checkbox"
                            checked={emailForm.imap_ssl}
                            onChange={(e) => setEmailForm((f) => ({ ...f, imap_ssl: e.target.checked }))}
                            className="h-3.5 w-3.5 accent-[var(--primary)]"
                          />
                          IMAP 使用 SSL/TLS
                        </label>
                        <label className="flex items-center gap-2 text-[var(--foreground)]">
                          <input
                            type="checkbox"
                            checked={emailForm.smtp_ssl}
                            onChange={(e) => setEmailForm((f) => ({ ...f, smtp_ssl: e.target.checked }))}
                            className="h-3.5 w-3.5 accent-[var(--primary)]"
                          />
                          SMTP 使用 SSL/TLS
                        </label>
                      </div>
                      <p className="text-[11px] text-[var(--muted-foreground)]">
                        {emailStatusLoading
                          ? '正在读取已保存的配置…'
                          : 'QQ / 163 / Gmail 等个人邮箱需用「授权码」而非登录密码（在邮箱网页版设置里生成）；主机地址按邮箱后缀自动识别。'}
                      </p>
                      <div className="flex justify-end gap-2">
                        <button
                          type="button"
                          onClick={() => setUtilityModal(null)}
                          className="rounded-lg border border-[var(--border-subtle)] px-3.5 py-1.5 text-xs font-medium text-[var(--muted-foreground)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--foreground)] cursor-pointer"
                        >
                          取消
                        </button>
                        <button
                          type="button"
                          disabled={emailSaving || !emailForm.email_address.trim() || !emailForm.password}
                          onClick={() => void handleSaveEmail()}
                          className="aos-cta-pill !py-1.5 !px-3.5 !text-xs disabled:opacity-50"
                        >
                          {emailSaving ? <Loader2 size={13} className="animate-spin" /> : <Check size={13} />}
                          {emailSaving ? '保存中…' : '保存配置'}
                        </button>
                      </div>
                    </>
                  )}
                </div>
              )}

              {utilityModal === 'usage' && (
                <div className="space-y-4 text-xs">
                  {usageLoading ? (
                    <div className="space-y-3">
                      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
                        {Array.from({ length: 6 }).map((_, i) => (
                          <div key={i} className="h-16 animate-pulse rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-2)]" />
                        ))}
                      </div>
                      <div className="h-40 animate-pulse rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-2)]" />
                      <div className="h-24 animate-pulse rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-2)]" />
                    </div>
                  ) : usageError || !myUsage ? (
                    <div className="rounded-xl border border-dashed border-[var(--border-medium)] p-8 text-center text-[var(--muted-foreground)]">
                      {usageError || '暂无法获取用量数据'}
                    </div>
                  ) : (
                    <>
                      {/* KPI 卡片：全部来自 my-usage 真实数据 */}
                      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
                        {[
                          { label: '运行次数', value: formatNumber(myUsage.runs), icon: BarChart2 },
                          { label: '总 Token', value: formatTokenNumber(myUsage.total_tokens), icon: Cpu },
                          { label: '输入 Token', value: formatTokenNumber(myUsage.input_tokens), icon: null },
                          { label: '输出 Token', value: formatTokenNumber(myUsage.output_tokens), icon: null },
                          { label: 'LLM 调用', value: formatNumber(myUsage.llm_calls), icon: null },
                          { label: '工具调用', value: formatNumber(myUsage.tool_calls), icon: null },
                        ].map((kpi) => {
                          const Icon = kpi.icon;
                          return (
                            <div key={kpi.label} className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-1)] p-3">
                              <div className="flex items-center gap-1.5 text-[11px] text-[var(--muted-foreground)]">
                                {Icon && <Icon size={12} />}
                                {kpi.label}
                              </div>
                              <div className="mt-1.5 text-xl font-bold tabular-nums tracking-tight text-[var(--foreground)]">{kpi.value}</div>
                            </div>
                          );
                        })}
                      </div>
                      {myUsage.estimated_runs > 0 && (
                        <div className="text-[11px] text-[var(--muted-foreground)]">
                          其中 <span className="font-semibold text-[var(--foreground)]">{myUsage.estimated_runs}</span> 次运行为估算值（上游未回流 usage）
                        </div>
                      )}
                      {/* 今日配额：token / 图片额度与剩余（管理员 -1 = 不限） */}
                      {myUsage.quota && (
                        <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-1)] p-3.5">
                          <div className="mb-2.5 flex items-center justify-between">
                            <h4 className="font-semibold text-[var(--foreground)]">今日配额</h4>
                            <span className="text-[10.5px] text-[var(--muted-foreground)]">每日重置 · 发布作品可获额外额度</span>
                          </div>
                          <div className="grid gap-3 sm:grid-cols-2">
                            {[
                              { key: 'token', label: 'Token 额度', q: myUsage.quota.token },
                              { key: 'image', label: '生图额度', q: myUsage.quota.image },
                            ].map(({ key, label, q }) => {
                              // quota=0（关闭配额）时 remaining=-1 也表示不限
                              const unlimited = q.quota < 0 || q.remaining < 0;
                              const total = unlimited ? 0 : q.quota + (key === 'token' ? (myUsage.quota?.token.bonus_today ?? 0) : 0);
                              const pct = unlimited ? 0 : total > 0 ? Math.min(100, Math.round((q.used / total) * 100)) : 100;
                              return (
                                <div key={key} className="rounded-lg border border-[var(--border-subtle)] p-2.5">
                                  <div className="flex items-center justify-between text-[11px]">
                                    <span className="text-[var(--muted-foreground)]">{label}</span>
                                    <span className="font-semibold tabular-nums text-[var(--foreground)]">
                                      {unlimited ? '不限' : `${formatNumber(q.used)} / ${formatNumber(total)}`}
                                    </span>
                                  </div>
                                  <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-[var(--surface-2)]">
                                    <div
                                      className={`h-full rounded-full ${pct >= 90 ? 'bg-rose-500' : pct >= 65 ? 'bg-amber-500' : 'bg-emerald-500'}`}
                                      style={{ width: unlimited ? '100%' : `${pct}%` }}
                                    />
                                  </div>
                                  <div className="mt-1.5 text-[10px] tabular-nums text-[var(--muted-foreground)]">
                                    {unlimited ? '管理员不受配额限制' : `剩余 ${formatNumber(q.remaining)}${key === 'token' && (myUsage.quota?.token.bonus_today ?? 0) > 0 ? ` · 含今日奖励 ${formatNumber(myUsage.quota!.token.bonus_today)}` : ''}`}
                                  </div>
                                </div>
                              );
                            })}
                          </div>
                        </div>
                      )}


                      <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-1)] p-3.5">
                        <div className="mb-2 flex items-center justify-between">
                          <h4 className="font-semibold text-[var(--foreground)]">按天趋势</h4>
                          <span className="text-[10.5px] text-[var(--muted-foreground)]">最近 {myUsage.days || 14} 天</span>
                        </div>
                        <UsageTrendChart points={myUsage.daily} />
                      </div>

                      <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-1)] p-3.5">
                        <div className="mb-2.5 flex items-center justify-between">
                          <h4 className="font-semibold text-[var(--foreground)]">按模型 Token 占比</h4>
                          <span className="text-[10.5px] text-[var(--muted-foreground)]">{myUsage.models.length} 个模型</span>
                        </div>
                        <UsageModelShare models={myUsage.models} />
                      </div>
                    </>
                  )}
                </div>
              )}
            </motion.div>
          </motion.div>
        )}
      </AnimatePresence>

      {/* 集成配置子模态框：createPortal 到 body，避免 fixed 被 transform 裁剪；关闭不影响市场弹窗 */}
      {configTarget && createPortal(
        <motion.div
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          onClick={() => setConfigTarget(null)}
          className="fixed inset-0 z-[60] flex items-center justify-center bg-black/45 p-4 backdrop-blur-xs"
        >
          <motion.div
            role="dialog"
            aria-modal="true"
            aria-label={`配置 ${configTarget.name}`}
            initial={{ opacity: 0, scale: 0.96, y: 12 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            onClick={(e) => e.stopPropagation()}
            className="aos-glass-surface w-full max-w-md space-y-4 rounded-2xl p-5 shadow-2xl"
          >
            <div className="flex items-center justify-between">
              <h3 className="text-[15px] font-semibold text-[var(--foreground)]">配置 {configTarget.name}</h3>
              <button
                type="button"
                aria-label="关闭配置"
                onClick={() => setConfigTarget(null)}
                className="flex h-7 w-7 items-center justify-center rounded-lg bg-[var(--surface-2)] text-[var(--muted-foreground)] hover:text-[var(--foreground)] cursor-pointer"
              >
                <X size={15} />
              </button>
            </div>

            {configLoading ? (
              <div className="flex items-center justify-center gap-2 rounded-xl border border-[var(--border-subtle)] p-8 text-[var(--muted-foreground)]">
                <Loader2 size={14} className="animate-spin" /> 加载凭据字段…
              </div>
            ) : configTemplate && configTemplate.length > 0 ? (
              <div className="space-y-3">
                {configTemplate.map((field) => (
                  <label key={field.key} className="flex flex-col gap-1.5">
                    <span className="text-xs font-medium text-[var(--foreground)]">
                      {field.label || field.key}
                      {field.required && <span className="ml-0.5 text-rose-500">*</span>}
                    </span>
                    <Input
                      type={field.type === 'password' ? 'password' : 'text'}
                      value={configValues[field.key] ?? ''}
                      onChange={(e) => setConfigValues((v) => ({ ...v, [field.key]: e.target.value }))}
                      placeholder={field.placeholder || ''}
                      className="!h-9 !text-xs"
                    />
                    {field.help_text && <span className="text-[10.5px] text-[var(--muted-foreground)]">{field.help_text}</span>}
                    {field.help_url && (
                      <a href={field.help_url} target="_blank" rel="noreferrer" className="text-[10.5px] text-[var(--primary)] hover:underline">
                        如何获取？
                      </a>
                    )}
                  </label>
                ))}
              </div>
            ) : (
              <div className="rounded-xl border border-dashed border-[var(--border-medium)] p-6 text-center text-xs text-[var(--muted-foreground)]">
                该集成无需配置凭据。
              </div>
            )}

            {configError && (
              <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 p-2.5 text-[11px] text-rose-600 dark:text-rose-400">
                {configError}
              </div>
            )}

            <div className="flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setConfigTarget(null)}
                className="rounded-lg border border-[var(--border-subtle)] px-3.5 py-1.5 text-xs font-medium text-[var(--muted-foreground)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--foreground)] cursor-pointer"
              >
                取消
              </button>
              <button
                type="button"
                disabled={configSaving || configLoading}
                onClick={() => void handleSaveConfig()}
                className="aos-cta-pill !py-1.5 !px-3.5 !text-xs disabled:opacity-50"
              >
                {configSaving ? <Loader2 size={13} className="animate-spin" /> : <Check size={13} />}
                {configSaving ? '保存中…' : '保存'}
              </button>
            </div>
          </motion.div>
        </motion.div>,
        document.body,
      )}

    <AlertDialog open={deletingSessionId !== null} onOpenChange={(next) => !next && setDeletingSessionId(null)}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>删除对话</AlertDialogTitle>
          <AlertDialogDescription>
            确认删除这条对话？该操作不可撤销，对话消息与统计记录会一并删除。
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>取消</AlertDialogCancel>
          <AlertDialogAction
            className="bg-rose-600 text-white hover:bg-rose-600/90"
            onClick={(event) => { event.preventDefault(); void confirmDeleteSession(); }}
          >
            确认删除
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
    </div>
  );
};
