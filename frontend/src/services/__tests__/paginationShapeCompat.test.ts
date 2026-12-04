import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

/**
 * 回归：`apiFetchPaged` 必须兼容四种后端分页形态（§5.4）。
 *
 * 背景：后端目前并存四种形态
 *   ① X-Total-Count 响应头（knowledge）
 *   ② { items, pagination: { total } }（审批中心）
 *   ③ { items, total }（users / conversations）
 *   ④ { items, count }（app_platform，无 total）
 *
 * 统一目标是 { items, total, limit, offset }。这里做**读取侧兼容**：
 * 四种都能正确取出 items 与 total，老端点无需一次性改造。
 */

function makeResponse(body: unknown, headers: Record<string, string> = {}) {
  return {
    ok: true,
    status: 200,
    headers: { get: (k: string) => headers[k] ?? null },
    json: async () => body,
  };
}

describe('apiFetchPaged 分页形态兼容', () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    fetchMock = vi.fn();
    vi.stubGlobal('fetch', fetchMock);
    // 完整的 Storage 形状：缺 `clear` 会让后续测试文件里的
    // `localStorage.clear()` 抛 TypeError（stub 会跨文件泄漏到
    // 同一线程的后续用例 —— 实测导致 adminTabPermissions 7 条全红）。
    vi.stubGlobal('localStorage', {
      getItem: () => 'tok',
      setItem: () => undefined,
      removeItem: () => undefined,
      clear: () => undefined,
      key: () => null,
      length: 0,
    });
  });

  afterEach(() => {
    // 必须还原：stubGlobal 的 localStorage 会污染同线程后续测试文件
    vi.unstubAllGlobals();
  });

  it('形态①：X-Total-Count 响应头', async () => {
    fetchMock.mockResolvedValue(makeResponse([{ id: 1 }], { 'X-Total-Count': '42' }));
    const { apiFetchPaged } = await import('../apiClient');
    const r = await apiFetchPaged<{ id: number }[]>('/api/x');
    expect(r.items).toEqual([{ id: 1 }]);
    expect(r.total).toBe(42);
  });

  it('形态②：{ items, pagination: { total } }', async () => {
    fetchMock.mockResolvedValue(
      makeResponse({ items: [{ id: 2 }], pagination: { total: 99, pages: 10 } }),
    );
    const { apiFetchPaged } = await import('../apiClient');
    const r = await apiFetchPaged<{ id: number }[]>('/api/x');
    expect(r.items).toEqual([{ id: 2 }]);
    expect(r.total).toBe(99);
  });

  it('形态③：{ items, total }', async () => {
    fetchMock.mockResolvedValue(makeResponse({ items: [{ id: 3 }], total: 7 }));
    const { apiFetchPaged } = await import('../apiClient');
    const r = await apiFetchPaged<{ id: number }[]>('/api/x');
    expect(r.items).toEqual([{ id: 3 }]);
    expect(r.total).toBe(7);
  });

  it('形态④：{ items, count }', async () => {
    fetchMock.mockResolvedValue(makeResponse({ items: [{ id: 4 }], count: 5 }));
    const { apiFetchPaged } = await import('../apiClient');
    const r = await apiFetchPaged<{ id: number }[]>('/api/x');
    expect(r.items).toEqual([{ id: 4 }]);
    expect(r.total).toBe(5);
  });

  it('裸数组 + 无响应头 → total 0（不炸）', async () => {
    fetchMock.mockResolvedValue(makeResponse([{ id: 5 }]));
    const { apiFetchPaged } = await import('../apiClient');
    const r = await apiFetchPaged<{ id: number }[]>('/api/x');
    expect(r.items).toEqual([{ id: 5 }]);
    expect(r.total).toBe(0);
  });

  it('顶层 total 优先于响应头', async () => {
    fetchMock.mockResolvedValue(
      makeResponse({ items: [], total: 11 }, { 'X-Total-Count': '999' }),
    );
    const { apiFetchPaged } = await import('../apiClient');
    const r = await apiFetchPaged<unknown[]>('/api/x');
    expect(r.total).toBe(11);
  });
});
