/**
 * 后台功能导航清单（侧栏「企业后台」面板用）。
 *
 * 与 AdminDashboard 的 ADMIN_GROUPS 一一对应（tab 值相同），用于左侧栏
 * 可展开的后台功能导航。只保留导航所需字段，业务描述仍在 AdminDashboard。
 *
 * 权限口径：导航项带 point/points（后端实际 require_perm 的权限点）时，
 * 前端按细粒度权限过滤，保证「后端关了 → 前端看不到」；没有 point 的
 * 自服务面板（记忆/API Key）才退回 cap 粗粒度过滤。canAccessAdminTab 是
 * 侧栏、卡片网格、深链校验共用的唯一判定函数，避免三处口径漂移。
 */
import { getStoredUser, hasPermissionPoint, hasCapability } from '../services/authTokenStore';
import {
  Activity, AppWindow, BellRing, BookOpen, Bot, Brain, Building2, Cpu,
  FlaskConical, Gauge, Globe, KeyRound, MessageSquare, MessageSquarePlus,
  Network, Plug, Puzzle, Settings, ShieldAlert, ShieldBan, Sparkles,
  Trash2, Users,
  type LucideIcon,
} from 'lucide-react';

export interface AdminNavItem {
  tab: string;
  label: string;
  icon: LucideIcon;
  cap: string;
  point?: string;
  points?: string[];
}

export interface AdminNavGroup {
  key: string;
  label: string;
  icon: LucideIcon;
  items: AdminNavItem[];
}

export const ADMIN_NAV_GROUPS: AdminNavGroup[] = [
  {
    key: 'content', label: '对话与内容', icon: MessageSquare,
    items: [
      { tab: 'approvals', label: '审批中心', icon: ShieldAlert, cap: 'approval:review', points: ['approval:review', 'gallery:approve', 'settings:edit'] },
      { tab: 'announcements', label: '公告设计', icon: BellRing, cap: 'announcement:manage', point: 'announcement:create' },
      // 决策 2（2026-12-04）：保留入口，只把"管理全量"语义的标题改掉。
      // 后端只返回当前用户自己的会话，标题不能暗示管理员能看别人的。
      { tab: 'history', label: '会话记录', icon: MessageSquare, cap: 'user:manage', point: 'conversation:view_own' },
      { tab: 'user_analytics', label: '用户行为分析', icon: Activity, cap: 'audit:view', point: 'audit:stats' },
      { tab: 'memory', label: '记忆管理', icon: Brain, cap: 'user:manage' },
      { tab: 'traces', label: '我的运行记录', icon: Activity, cap: 'user:manage', point: 'conversation:view_own' },
      { tab: 'feedback', label: '反馈中心', icon: MessageSquarePlus, cap: 'user:manage', point: 'gallery:approve' },
    ],
  },
  {
    key: 'knowledge', label: '智能体与能力', icon: Cpu,
    items: [
      { tab: 'agents', label: '智能体配置', icon: Bot, cap: 'agent:manage', point: 'agent:edit' },
      { tab: 'skills', label: 'Skill 管理', icon: Puzzle, cap: 'agent:manage', point: 'skill:edit' },
      { tab: 'tool_policy', label: '能力限制', icon: ShieldBan, cap: 'agent:manage', point: 'tool:configure' },
      { tab: 'knowledge', label: '知识库与 Wiki', icon: BookOpen, cap: 'knowledge:manage', point: 'kb:edit' },
      { tab: 'website_deploys', label: '网站部署审批', icon: Globe, cap: 'gallery:manage', point: 'gallery:approve' },
      { tab: 'app_platform', label: '网站应用化平台', icon: AppWindow, cap: 'gallery:manage', points: ['app:manage', 'gallery:approve'] },
      { tab: 'llm_providers', label: 'AI 提供商', icon: Sparkles, cap: 'provider:manage', point: 'provider:manage' },
      { tab: 'evals', label: '回归评测', icon: FlaskConical, cap: 'user:manage', point: 'audit:metrics' },
    ],
  },
  {
    key: 'gateway', label: '组织与系统', icon: Building2,
    items: [
      { tab: 'users', label: '用户与角色管理', icon: Users, cap: 'user:manage', point: 'user:view' },
      { tab: 'permissions', label: 'Casbin 权限矩阵', icon: Building2, cap: 'user:manage', point: 'role:manage' },
      { tab: 'integrations', label: '第三方集成与 MCP', icon: Plug, cap: 'user:manage', points: ['provider:manage', 'tool:configure'] },
      { tab: 'api_keys', label: '平台级 API Key', icon: KeyRound, cap: 'apikey:manage' },
      { tab: 'gateway', label: '对外接口网关', icon: Network, cap: 'user:manage', point: 'provider:manage' },
      { tab: 'task_queue', label: '任务队列', icon: Cpu, cap: 'user:manage', point: 'settings:edit' },
      { tab: 'quota', label: '配额与限流', icon: Gauge, cap: 'audit:view', point: 'settings:edit' },
      { tab: 'recycle_bin', label: '回收站', icon: Trash2, cap: 'system:settings', point: 'system:dangerous' },
      { tab: 'settings', label: '系统设置', icon: Settings, cap: 'system:settings', point: 'settings:edit' },
    ],
  },
];

/**
 * 是否能访问某个后台 tab（侧栏 / 卡片网格 / 深链校验共用的唯一判定）。
 *
 * - 导航项声明了 point/points：按后端实际 require_perm 的权限点判断，
 *   后端关掉该点 → 前端菜单/卡片/深链一起消失，口径一致。
 * - 未声明 point 的自服务面板（memory / api_keys）：退回 cap 粗粒度判断。
 * - 未知 tab：返回 true，由路由层的 canEnterAdmin 兜底（组视图）。
 */
export function canAccessAdminTab(tab: string): boolean {
  // `getStoredUser()` 提到循环外（2026-12-04，§5.3）：
  // 此前在 `for` 内每个 tab 调一次，渲染后台侧栏一轮就是 24 次
  // localStorage 读取 + JSON.parse，而 AppShell 在流式期间每帧重渲染。
  const user = getStoredUser();
  for (const group of ADMIN_NAV_GROUPS) {
    const item = group.items.find((it) => it.tab === tab);
    if (!item) continue;
    // 旧缓存没有 permissions 字段（/auth/me 还没刷新）：退回 cap 判断，
    // 避免首帧菜单全空；字段存在才严格按细粒度权限点（后端关了前端看不到）。
    if (!user?.permissions) return hasCapability(item.cap);
    if (item.points) return item.points.some((p) => hasPermissionPoint(p));
    if (item.point) return hasPermissionPoint(item.point);
    return hasCapability(item.cap);
  }
  return true;
}
