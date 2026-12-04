/**
 * 后台菜单/卡片/深链权限判定：后端关了权限点，前端对应面板必须消失。
 *
 * canAccessAdminTab 是侧栏、卡片网格、深链校验共用的唯一函数，
 * 声明 point 的项按后端实际 require_perm 的权限点判断（与 /auth/me 下发的
 * permissions[] 同一口径）；无 point 的自服务面板退回 capability。
 */
import { describe, expect, it, beforeEach } from 'vitest';

import { canAccessAdminTab } from '@/config/adminNav';
import { clearAuthSession, setAuthSession } from '@/services/authTokenStore';

const login = (permissions: string[], capabilities: string[] = ['user:manage']) =>
  setAuthSession({
    access_token: 'tok',
    user: {
      id: 1, email: 'a@b.com', name: 'T', role: 'admin', is_active: true,
      capabilities, permissions, can_enter_admin: true,
    } as never,
  });

describe('后台面板按权限点过滤', () => {
  beforeEach(() => {
    clearAuthSession();
    localStorage.clear();
  });

  it('关闭 user:view 后用户管理面板不可见（即使有 user:manage capability）', () => {
    login(['user:create', 'user:edit']);
    // user:edit 隐含 user:view 由后端展开；前端缓存里没展开就视为无权
    expect(canAccessAdminTab('users')).toBe(false);
  });

  it('下发 user:view 后用户管理面板可见', () => {
    login(['user:view']);
    expect(canAccessAdminTab('users')).toBe(true);
  });

  it('关闭 audit:logs 后运行追踪面板不可见', () => {
    login(['user:view']);
    expect(canAccessAdminTab('traces')).toBe(false);
  });

  it('下发 conversation:view_own 后运行追踪面板可见（只看自己）', () => {
    login(['conversation:view_own']);
    expect(canAccessAdminTab('traces')).toBe(true);
  });

  it('多权限点面板任一命中即可见（网站应用化平台）', () => {
    login(['app:manage']);
    expect(canAccessAdminTab('app_platform')).toBe(true);
    clearAuthSession();
    login(['gallery:approve']);
    expect(canAccessAdminTab('app_platform')).toBe(true);
    clearAuthSession();
    login(['user:view']);
    expect(canAccessAdminTab('app_platform')).toBe(false);
  });

  it('无 point 的自服务面板（记忆/API Key）仍按 capability 判断', () => {
    login([], ['user:manage', 'apikey:manage']);
    expect(canAccessAdminTab('memory')).toBe(true);
    expect(canAccessAdminTab('api_keys')).toBe(true);
  });

  it('旧缓存无 permissions 字段时退回 capability，不让升级把人挡在门外', () => {
    setAuthSession({
      access_token: 'tok',
      user: { id: 1, email: 'a@b.com', name: 'T', role: 'admin', is_active: true, capabilities: ['user:manage'] } as never,
    });
    expect(canAccessAdminTab('users')).toBe(true);
  });
});
