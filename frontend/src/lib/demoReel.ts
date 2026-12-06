/**
 * Demo Reel — 宣传片态的"表演层"
 *
 * 只在 ?demo=1 时激活。它不替换任何真实组件：通过 DOM 查询找到页面上
 * 已经存在的真实元素，给它们加上 onetake UI-reel 的表演——
 *   1) 一个组件突出（发光 + scale jump）
 *   2) 下一个组件从上一个的一部分长出来（色块传递）
 *   3) 组件依次登场（stagger），背景大片留白
 *
 * 动效来自 motion/react（产品已有依赖），曲线与 lib/motion.ts 同源。
 * 内容、数据、交互全部是产品真实的；这里只编排它们"怎么出场"。
 */
import { animate, stagger } from 'motion';

const EASE = [0.16, 1, 0.3, 1] as const; // easeOutQuint，与全站一致

function isDemo(): boolean {
  if (typeof document === 'undefined') return false;
  return document.documentElement.getAttribute('data-demo') === '1';
}

/** 呼吸：让主角组件像在"等你"（宣传片开场的生命感） */
export function breathe(el: Element, opts: { scale?: number; duration?: number } = {}) {
  if (!isDemo() || !el) return () => {};
  const { scale = 1.035, duration = 2.4 } = opts;
  const c = animate(
    el,
    { scale: [1, scale, 1] },
    { duration, repeat: Infinity, ease: 'easeInOut' },
  );
  return () => c.stop();
}

/** 突出：发光 + 一次 scale jump（UI reel 的 "payoff: jump in scale"） */
export function spotlight(el: Element, opts: { delay?: number; scale?: number } = {}) {
  if (!isDemo() || !el) return () => {};
  const { delay = 0, scale = 1.08 } = opts;
  const c = animate(
    el,
    {
      scale: [1, scale, 1],
      boxShadow: [
        '0 0 0 0 rgba(232,93,42,0)',
        '0 0 0 10px rgba(232,93,42,0.16), 0 24px 60px -20px rgba(232,93,42,0.45)',
        '0 0 0 0 rgba(232,93,42,0)',
      ],
    },
    { duration: 1.1, delay, ease: EASE },
  );
  return () => c.stop();
}

/** 依次登场：一组元素从下方 rises，stagger 0.09s（UI reel 的组件接力） */
export function revealGroup(els: Element[], opts: { delay?: number; y?: number } = {}) {
  if (!isDemo() || !els.length) return () => {};
  const { delay = 0, y = 28 } = opts;
  const c = animate(
    els,
    { opacity: [0, 1], y: [y, 0], scale: [0.96, 1] },
    { delay: delay || stagger(0.09), duration: 0.7, ease: EASE },
  );
  return () => c.stop();
}

/** 色块传递：一条强调色从左扫过组件（UI reel 的 accent baton） */
export function colorBaton(el: Element, opts: { delay?: number; color?: string } = {}) {
  if (!isDemo() || !el) return () => {};
  const { delay = 0, color = 'rgba(232,93,42,0.9)' } = opts;
  const wipe = document.createElement('div');
  wipe.setAttribute('data-demo-wipe', '1');
  wipe.style.cssText =
    'position:absolute;inset:0;background:' + color +
    ';border-radius:inherit;transform-origin:left center;transform:scaleX(0);pointer-events:none;mix-blend-mode:multiply;z-index:5';
  const host = el as HTMLElement;
  if (getComputedStyle(host).position === 'static') host.style.position = 'relative';
  host.appendChild(wipe);
  const c = animate(wipe, { scaleX: [0, 1, 0] }, { delay, duration: 0.9, ease: EASE });
  return () => { c.stop(); wipe.remove(); };
}

/**
 * 自动编排：挂到真实页面上，按 UI reel 语法表演首页/聊天页。
 * 返回 cleanup。调用方在 useEffect 里挂。
 */
export function playReel(page: 'home' | 'chat' | 'gallery'): () => void {
  if (!isDemo()) return () => {};
  const stops: Array<() => void> = [];
  const stopsAll = () => stops.forEach((s) => s());

  const raf = requestAnimationFrame(() => schedulePage(page, stops));
  // 循环播放：宣传片态是"持续表演"，每 8 秒一轮，
  // 保证录屏脚本在任何 settle 时机进入都能抓到完整动效。
  let gen = 0;
  const loop = window.setInterval(() => {
    stopsAll();
    stops.length = 0;
    gen += 1;
    requestAnimationFrame(() => schedulePage(page, stops));
  }, 8000);
  return () => { cancelAnimationFrame(raf); window.clearInterval(loop); stopsAll(); };
}

function schedulePage(page: 'home' | 'chat' | 'gallery', stops: Array<() => void>) {
  const q = (s: string) => Array.from(document.querySelectorAll(s));
  if (page === 'home') {
    const headline = q('h1')[0];
    const composer = q('.aos-composer-card')[0];
    const cards = q('.aos-workflow-card');
    if (headline) { const c = animate(headline, { opacity: [0, 1], y: [40, 0], filter: ['blur(12px)', 'blur(0px)'] }, { duration: 0.9, ease: EASE }); stops.push(() => c.stop()); }
    if (composer) {
      const h = composer as HTMLElement;
      const c = animate(h, { opacity: [0, 1], y: [120, 0], scale: [0.82, 1.14, 1] }, { duration: 1.5, delay: 0.55, ease: EASE });
      stops.push(() => c.stop()); stops.push(breathe(h)); stops.push(colorBaton(h, { delay: 1.5 }));
    }
    if (cards.length) {
      const els = cards.slice(0, 4) as HTMLElement[];
      const c = animate(els, { opacity: [0, 1], y: [70, 0], x: [-40, 0], scale: [0.85, 1] }, { duration: 0.85, delay: (i: number) => 2.1 + i * 0.14, ease: EASE });
      stops.push(() => c.stop()); stops.push(colorBaton(els[0], { delay: 2.9 })); stops.push(spotlight(els[0], { delay: 3.0, scale: 1.06 }));
    }
  } else if (page === 'chat') {
    const composer = q('textarea')[0]?.parentElement;
    const chips = q('[class*="aos-workflow-card"]').slice(0, 4);
    if (composer) { const h = composer as HTMLElement; const c = animate(h, { opacity: [0, 1], y: [80, 0], scale: [0.9, 1.06, 1] }, { duration: 1.2, delay: 0.4, ease: EASE }); stops.push(() => c.stop()); stops.push(breathe(h)); stops.push(colorBaton(h, { delay: 1.0 })); }
    if (chips.length) { const c = animate(chips, { opacity: [0, 1], y: [50, 0], scale: [0.9, 1] }, { duration: 0.8, delay: (i: number) => 1.3 + i * 0.12, ease: EASE }); stops.push(() => c.stop()); }
  } else if (page === 'gallery') {
    const cards = q('article, [class*="card"]').slice(0, 6);
    if (cards.length) { const c = animate(cards, { opacity: [0, 1], y: [60, 0], scale: [0.92, 1] }, { duration: 0.9, delay: (i: number) => 0.3 + i * 0.11, ease: EASE }); stops.push(() => c.stop()); stops.push(spotlight(cards[0], { delay: 1.5 })); stops.push(colorBaton(cards[0], { delay: 1.6 })); }
  }
}
