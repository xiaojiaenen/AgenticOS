/**
 * 回归：卡片流懒加载（渐进展示）计数。
 *
 * 作品库/首页作品一次拿到全部数据，但一次渲染 200 张卡片会卡。这里锁定：
 * 默认只展示 step 条；哨兵进入视口再追加；筛选/搜索变化时回到第一批。
 */
import { describe, expect, it, beforeEach, afterEach } from 'vitest';
import React from 'react';
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { useLazyCount } from '../useLazyCount';

class FakeIO {
  static instances: FakeIO[] = [];
  cb: IntersectionObserverCallback;
  constructor(cb: IntersectionObserverCallback) {
    this.cb = cb;
    FakeIO.instances.push(this);
  }
  observe() {}
  disconnect() {}
  unobserve() {}
  takeRecords(): IntersectionObserverEntry[] {
    return [];
  }
  fire() {
    this.cb(
      [{ isIntersecting: true } as IntersectionObserverEntry],
      this as unknown as IntersectionObserver,
    );
  }
}

const Harness: React.FC<{ total: number; step: number; resetKey: string }> = ({
  total,
  step,
  resetKey,
}) => {
  const { visibleCount, sentinelRef } = useLazyCount(total, step, resetKey);
  return (
    <div>
      <span data-testid="count">{visibleCount}</span>
      {visibleCount < total && <div data-testid="sentinel" ref={sentinelRef} />}
    </div>
  );
};

describe('useLazyCount', () => {
  const original = globalThis.IntersectionObserver;
  let container: HTMLDivElement;
  let root: ReturnType<typeof createRoot>;

  beforeEach(() => {
    FakeIO.instances = [];
    (globalThis as unknown as { IntersectionObserver: unknown }).IntersectionObserver = FakeIO;
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    (globalThis as unknown as { IntersectionObserver: unknown }).IntersectionObserver = original;
  });

  const count = () => container.querySelector('[data-testid="count"]')?.textContent;

  it('默认只展示第一批，滚动哨兵出现后追加', () => {
    act(() => root.render(<Harness total={100} step={12} resetKey="a" />));
    expect(count()).toBe('12');
    const io = FakeIO.instances.at(-1)!;
    act(() => io.fire());
    expect(count()).toBe('24');
  });

  it('总数小于一批时直接展示全部', () => {
    act(() => root.render(<Harness total={5} step={12} resetKey="a" />));
    expect(count()).toBe('5');
  });

  it('resetKey 变化（筛选/搜索）时回到第一批', () => {
    act(() => root.render(<Harness total={100} step={12} resetKey="a" />));
    act(() => FakeIO.instances.at(-1)!.fire());
    expect(count()).toBe('24');
    act(() => root.render(<Harness total={100} step={12} resetKey="b" />));
    expect(count()).toBe('12');
  });
});
