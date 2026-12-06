/**
 * DemoReelHost — 宣传片态的表演层宿主
 *
 * 挂在 AppShell / App 根部即可。它在 ?demo=1 时按当前路由自动给真实组件
 * 编排 UI-reel 表演（见 lib/demoReel.ts），不动任何真实组件的逻辑。
 */
import { useEffect } from 'react';
import { useLocation } from 'react-router-dom';
import { playReel } from '../../lib/demoReel';

export function DemoReelHost() {
  const { pathname } = useLocation();

  useEffect(() => {
    if (document.documentElement.getAttribute('data-demo') !== '1') return;
    const page = pathname === '/' ? 'home' : pathname.startsWith('/chat') ? 'chat' : pathname.startsWith('/gallery') ? 'gallery' : null;
    if (!page) return;
    // 路由切换后真实组件需要一帧挂载；playReel 内部再等一帧查询 DOM
    const timer = window.setTimeout(() => playReel(page), 120);
    return () => window.clearTimeout(timer);
  }, [pathname]);

  return null;
}
