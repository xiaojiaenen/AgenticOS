/**
 * 后台导航带状态：让管理后台的「返回 + 模块标题 + 权限点」能渲染在
 * AppShell 顶栏（快捷跳转右侧），而不是在页面里另起一条导航带造成双标题。
 *
 * 只在 /admin 路由下由 AdminDashboard 写入；离开时清空，顶栏恢复空闲态。
 */
import { create } from 'zustand';

export interface AdminHeaderState {
  /** 当前模块标题；null 表示不在具体模块里 */
  title: string | null;
  cap: string | null;
  onBack: (() => void) | null;
  setHeader: (payload: { title: string | null; cap: string | null; onBack: (() => void) | null }) => void;
  clearHeader: () => void;
}

export const useAdminHeaderStore = create<AdminHeaderState>((set) => ({
  title: null,
  cap: null,
  onBack: null,
  setHeader: (payload) => set(payload),
  clearHeader: () => set({ title: null, cap: null, onBack: null }),
}));
