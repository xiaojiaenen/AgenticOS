import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import {
  normalizeDisplayMode,
  readDisplayMode,
} from '../../components/a2ui/A2uiDisplayFrame';
import {
  loadA2uiState,
  saveA2uiState,
  flushA2uiState,
  clearA2uiState,
} from '../../components/a2ui/a2uiStatePersistence';

/**
 * 回归：A2UI 展示模式 + widget 状态持久化（§7.3 / §7.4）。
 *
 * ## 展示模式
 *
 * A2UI 协议只规定「画什么」，不规定「画在哪」。只有 inline 时：
 * 4–8 项并列候选会把消息拉得很长；复杂表单挤在气泡里字段全被压扁；
 * 生成过程中的预览滚上去就看不到。
 *
 * 后端在 `createSurface.display` 下发模式（应用层扩展），前端按模式选容器。
 *
 * ## 状态持久化
 *
 * 用户填了 5 个字段 → 刷新页面 → 之前填的全丢。DataModel 只活在组件
 * 内存里。现在按 `a2ui:<sessionId>:<surfaceId>` 存 localStorage。
 */

describe('展示模式归一化', () => {
  it('认识四种模式', () => {
    expect(normalizeDisplayMode('inline')).toBe('inline');
    expect(normalizeDisplayMode('carousel')).toBe('carousel');
    expect(normalizeDisplayMode('fullscreen')).toBe('fullscreen');
    expect(normalizeDisplayMode('pip')).toBe('pip');
  });

  it('未知模式退化为 inline（向前兼容）', () => {
    // 后端加新模式不该让旧前端白屏
    expect(normalizeDisplayMode('brand_new_mode')).toBe('inline');
    expect(normalizeDisplayMode(undefined)).toBe('inline');
    expect(normalizeDisplayMode(null)).toBe('inline');
    expect(normalizeDisplayMode(42)).toBe('inline');
  });

  it('大小写不敏感', () => {
    expect(normalizeDisplayMode('CAROUSEL')).toBe('carousel');
  });
});

describe('从消息序列读模式', () => {
  it('从 createSurface.display 读', () => {
    const msgs = [
      { version: 'v0.9', createSurface: { surfaceId: 's1', display: 'carousel' } },
    ];
    expect(readDisplayMode(msgs)).toBe('carousel');
  });

  it('没有 display 字段时为 inline', () => {
    const msgs = [{ version: 'v0.9', createSurface: { surfaceId: 's1' } }];
    expect(readDisplayMode(msgs)).toBe('inline');
  });

  it('跳过非 createSurface 消息', () => {
    const msgs = [
      { updateComponents: { surfaceId: 's1', components: [] } },
      { createSurface: { surfaceId: 's1', display: 'fullscreen' } },
    ];
    expect(readDisplayMode(msgs)).toBe('fullscreen');
  });

  it('空数组/脏数据安全退化', () => {
    expect(readDisplayMode([])).toBe('inline');
    expect(readDisplayMode([null, 42, 'x'])).toBe('inline');
  });
});

describe('widget 状态持久化', () => {
  const SID = 'sess-1';
  const SURF = 'surf-a';

  beforeEach(() => {
    localStorage.clear();
    vi.useFakeTimers();
  });

  afterEach(() => {
    flushA2uiState();
    vi.useRealTimers();
    localStorage.clear();
  });

  it('存了能读回来', () => {
    saveA2uiState(SID, SURF, { name: '张三', level: '高' });
    vi.advanceTimersByTime(600); // 越过 500ms 节流
    expect(loadA2uiState(SID, SURF)).toEqual({ name: '张三', level: '高' });
  });

  it('没存过返回 null（调用方保持后端初值）', () => {
    expect(loadA2uiState(SID, 'never-saved')).toBeNull();
  });

  it('会话隔离：不同 session 互不干扰', () => {
    saveA2uiState('sess-A', SURF, { v: 'a' });
    saveA2uiState('sess-B', SURF, { v: 'b' });
    vi.advanceTimersByTime(600);
    expect(loadA2uiState('sess-A', SURF)).toEqual({ v: 'a' });
    expect(loadA2uiState('sess-B', SURF)).toEqual({ v: 'b' });
  });

  it('surface 隔离：同会话多块界面互不覆盖', () => {
    saveA2uiState(SID, 'surf-1', { v: 1 });
    saveA2uiState(SID, 'surf-2', { v: 2 });
    vi.advanceTimersByTime(600);
    expect(loadA2uiState(SID, 'surf-1')).toEqual({ v: 1 });
    expect(loadA2uiState(SID, 'surf-2')).toEqual({ v: 2 });
  });

  it('节流：连续输入只落盘一次', () => {
    const spy = vi.spyOn(Storage.prototype, 'setItem');
    saveA2uiState(SID, SURF, { a: 1 });
    saveA2uiState(SID, SURF, { a: 2 });
    saveA2uiState(SID, SURF, { a: 3 });
    vi.advanceTimersByTime(600);
    // 三次调用合并成一次 setItem（外加 probe 可能已清理）
    const writes = spy.mock.calls.filter((c) => String(c[0]).startsWith('a2ui:'));
    expect(writes.length).toBe(1);
    expect(loadA2uiState(SID, SURF)).toEqual({ a: 3 });
    spy.mockRestore();
  });

  it('空快照删除存档而不是存 {}', () => {
    saveA2uiState(SID, SURF, { a: 1 });
    vi.advanceTimersByTime(600);
    expect(loadA2uiState(SID, SURF)).toEqual({ a: 1 });
    saveA2uiState(SID, SURF, {});
    vi.advanceTimersByTime(600);
    expect(loadA2uiState(SID, SURF)).toBeNull();
  });

  it('flushA2uiState 立即落盘（卸载前调用）', () => {
    saveA2uiState(SID, SURF, { quick: true });
    flushA2uiState(); // 不等节流
    expect(loadA2uiState(SID, SURF)).toEqual({ quick: true });
  });

  it('clearA2uiState 清掉该会话全部存档', () => {
    saveA2uiState(SID, 'surf-1', { a: 1 });
    saveA2uiState(SID, 'surf-2', { b: 2 });
    saveA2uiState('other', 'surf-1', { c: 3 });
    vi.advanceTimersByTime(600);
    clearA2uiState(SID);
    expect(loadA2uiState(SID, 'surf-1')).toBeNull();
    expect(loadA2uiState(SID, 'surf-2')).toBeNull();
    // 别的会话不受影响
    expect(loadA2uiState('other', 'surf-1')).toEqual({ c: 3 });
  });

  it('缺 sessionId 时不持久化', () => {
    saveA2uiState(null, SURF, { a: 1 });
    saveA2uiState(undefined, SURF, { a: 1 });
    vi.advanceTimersByTime(600);
    expect(loadA2uiState(null, SURF)).toBeNull();
  });

  it('超大快照整条丢弃（不存半截）', () => {
    const huge = { blob: 'x'.repeat(40 * 1024) }; // > 32KB 上限
    saveA2uiState(SID, SURF, huge);
    vi.advanceTimersByTime(600);
    expect(loadA2uiState(SID, SURF)).toBeNull();
  });

  it('坏数据安全忽略', () => {
    localStorage.setItem(`a2ui:${SID}:${SURF}`, 'not-json{{{');
    expect(loadA2uiState(SID, SURF)).toBeNull();
  });
});

