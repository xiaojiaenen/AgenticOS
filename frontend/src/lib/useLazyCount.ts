/**
 * 渐进展示（懒加载）计数：滚动到哨兵时每次多显示 `step` 条。
 *
 * 适合「一次拿到全部、但一次渲染太多会卡」的卡片流（作品库 / 首页作品）。
 * 与真正的服务端分页互补：这里不改变请求策略，只控制 DOM 数量。
 */
import * as React from 'react';

export function useLazyCount(total: number, step = 12, resetKey?: unknown) {
  const [count, setCount] = React.useState(step);
  const sentinelRef = React.useRef<HTMLDivElement | null>(null);

  // 筛选 / 搜索 / 数据源变化时回到第一批，避免停在上一次的滚动位置
  React.useEffect(() => {
    setCount(step);
  }, [resetKey, step]);

  React.useEffect(() => {
    const el = sentinelRef.current;
    if (!el || count >= total) return;
    // 老环境/测试环境可能没有 IntersectionObserver：直接展示全部，不做渐进
    if (typeof IntersectionObserver === 'undefined') {
      setCount(total);
      return;
    }
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setCount((c) => Math.min(c + step, total));
        }
      },
      // 提前 240px 预取，滚动时几乎无感
      { rootMargin: '240px' },
    );
    io.observe(el);
    return () => io.disconnect();
  }, [count, total, step]);

  return { visibleCount: Math.min(count, total), sentinelRef };
}
