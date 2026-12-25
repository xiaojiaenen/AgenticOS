import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Navigate, useLocation, useSearchParams } from 'react-router-dom';
import { apiFetch, API_BASE_URL, ApiError } from '../services/apiClient';
import { clearAuthSession, isAuthenticated } from '../services/authService';

/**
 * 桌面客户端网页登录授权页（/desktop/authorize）。
 *
 * 桌面端在本地 127.0.0.1 起一次性回环监听并拉起浏览器访问本页：
 * - 未登录网页端：跳转 /login?from=<完整本页地址>，登录后回到本页；
 * - 已登录网页端：自动申请一次性授权码（不把 JWT 放进 URL），302 跳回
 *   http://127.0.0.1:<port>/callback?code=...&state=...，由客户端换取会话 token。
 */

const LOOPBACK_RE = /^http:\/\/127\.0\.0\.1:\d{1,5}\/callback$/;

export const DesktopAuthorize: React.FC = () => {
  const [searchParams] = useSearchParams();
  const location = useLocation();
  const redirectUri = searchParams.get('redirect_uri') ?? '';
  const state = searchParams.get('state') ?? '';

  const redirectValid = useMemo(() => {
    if (!LOOPBACK_RE.test(redirectUri)) return false;
    const port = Number(redirectUri.split(':')[2]?.split('/')[0]);
    return Number.isInteger(port) && port >= 1 && port <= 65535;
  }, [redirectUri]);

  const returnPath = useMemo(
    () => `${location.pathname}?${searchParams.toString()}`,
    [location.pathname, searchParams],
  );

  const [error, setError] = useState<string | null>(null);
  const [callbackUrl, setCallbackUrl] = useState<string | null>(null);
  const [redirecting, setRedirecting] = useState(false);
  const startedRef = useRef(false);

  const startHandoff = useCallback(async () => {
    setError(null);
    setRedirecting(true);
    try {
      const res = await apiFetch<{ code: string }>(
        `${API_BASE_URL}/api/v1/desktop/auth/code`,
        { method: 'POST', skip401: true },
        '获取登录授权失败',
      );
      const target = `${redirectUri}?code=${encodeURIComponent(res.code)}&state=${encodeURIComponent(state)}`;
      setCallbackUrl(target);
      window.location.replace(target);
    } catch (err) {
      setRedirecting(false);
      if (err instanceof ApiError && err.status === 401) {
        clearAuthSession();
        window.location.assign(`/login?from=${encodeURIComponent(returnPath)}`);
        return;
      }
      setError(err instanceof Error ? err.message : '获取登录授权失败，请重试');
    }
  }, [redirectUri, returnPath, state]);

  useEffect(() => {
    if (!redirectValid || !isAuthenticated() || startedRef.current) return;
    startedRef.current = true;
    void startHandoff();
  }, [redirectValid, startHandoff]);

  if (!redirectValid) {
    return (
      <Shell>
        <h1 className="text-lg font-semibold text-[var(--foreground)]">无法返回桌面客户端</h1>
        <p className="text-sm leading-relaxed text-[var(--muted-foreground)]">
          回调地址不合法或已过期。请回到桌面客户端点击「打开网页登录」重新发起。
        </p>
      </Shell>
    );
  }

  if (!isAuthenticated()) {
    return <Navigate to={`/login?from=${encodeURIComponent(returnPath)}`} replace />;
  }

  return (
    <Shell>
      <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-2xl bg-[var(--primary)]/10 text-xl font-semibold text-[var(--primary)]">
        A
      </div>
      <div className="space-y-1.5 text-center">
        <h1 className="text-lg font-semibold text-[var(--foreground)]">
          {redirecting ? '正在登录桌面客户端…' : '登录桌面客户端'}
        </h1>
        <p className="text-sm leading-relaxed text-[var(--muted-foreground)]">
          将使用当前网页账号完成桌面端登录，权限与工具范围由服务端按角色下发。
        </p>
      </div>
      {error && (
        <div className="rounded-xl border border-red-500/30 bg-red-500/10 px-3.5 py-2.5 text-xs leading-relaxed text-red-500">
          {error}
        </div>
      )}
      <div className="flex w-full flex-col gap-2.5 pt-1">
        {callbackUrl ? (
          <a
            href={callbackUrl}
            className="inline-flex w-full items-center justify-center rounded-xl bg-[var(--primary)] px-4 py-2.5 text-sm font-semibold text-[var(--primary-foreground)] transition hover:opacity-90"
          >
            立即返回桌面客户端
          </a>
        ) : (
          <button
            type="button"
            onClick={() => void startHandoff()}
            className="inline-flex w-full items-center justify-center rounded-xl bg-[var(--primary)] px-4 py-2.5 text-sm font-semibold text-[var(--primary-foreground)] transition hover:opacity-90"
          >
            {error ? '重试授权' : '授权并返回客户端'}
          </button>
        )}
        <p className="text-center text-[11px] leading-relaxed text-[var(--muted-foreground)]">
          授权成功后本页会自动跳转并提示你可以关闭标签页。
        </p>
      </div>
    </Shell>
  );
};

const Shell: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <div className="relative flex min-h-screen w-full items-center justify-center overflow-hidden bg-[var(--background)] px-6">
    <div className="aos-ambient-bg" aria-hidden="true" />
    <div className="aos-ambient-dots" aria-hidden="true" />
    <div className="aos-glass-surface relative z-10 flex w-full max-w-sm flex-col gap-4 rounded-3xl px-8 py-9">
      {children}
    </div>
  </div>
);
