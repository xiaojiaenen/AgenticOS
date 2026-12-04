/**
 * A2UI widget 状态持久化（§7.4）。
 *
 * ## 为什么需要
 *
 * 用户在一个表单卡片里填了 5 个字段，然后刷新页面（或切到别的会话再切回来）
 * —— 之前填的全丢。A2UI 的 DataModel 只活在组件内存里，组件卸载即失。
 *
 * ## 存什么、不存什么
 *
 * **只存用户交互产生的值**（表单输入、勾选、滑块），不存组件树本身
 * —— 组件树由后端下发，重放历史时会有；重复存会让 localStorage 翻倍。
 *
 * ## 作用域
 *
 * key = `a2ui:<sessionId>:<surfaceId>`。两个维度都必须有：
 * - 没有 `sessionId`：切到别的会话看到上一个会话的残留值
 * - 没有 `surfaceId`：一个会话里多块界面互相覆盖
 *
 * ## 容量与清理
 *
 * localStorage 只有 ~5MB，且是同步 API（写太频繁会卡主线程）。
 * 策略：
 * - 单条上限 32KB（超了就整条丢弃，不存半截 —— 半截数据比没数据更糟）
 * - 总条数上限 100（LRU 淘汰最久未写的）
 * - 写入节流 500ms（连续输入不逐字符落盘）
 * - 会话被删除时由上层调 `clearA2uiState(sessionId)`
 *
 * ## 为什么不用后端存
 *
 * 表单半填状态是**客户端瞬时状态**，不是业务数据。放后端意味着每次
 * 输入都要发请求（或者退出时批量发），成本远高于收益；而且多端登录时
 * "我在手机上填了一半"同步到桌面端反而是噪音。
 */
import type { DataModelSnapshot } from './a2uiDataBinding';

const PREFIX = 'a2ui';
const MAX_BYTES = 32 * 1024;
const MAX_ENTRIES = 100;
const THROTTLE_MS = 500;

/** 存储条目：值 + 最后写入时间（用于 LRU 淘汰）。 */
interface StoredEntry {
  v: DataModelSnapshot;
  t: number;
}

function storageKey(sessionId: string, surfaceId: string): string {
  return `${PREFIX}:${sessionId}:${surfaceId}`;
}

/** localStorage 可用性探测（隐私模式 / 配额耗尽会抛）。 */
function safeStorage(): Storage | null {
  try {
    if (typeof window === 'undefined') return null;
    const s = window.localStorage;
    const probe = '__a2ui_probe__';
    s.setItem(probe, '1');
    s.removeItem(probe);
    return s;
  } catch {
    return null;
  }
}

/** 列出本模块管理的全部 key。 */
function managedKeys(store: Storage): string[] {
  const out: string[] = [];
  for (let i = 0; i < store.length; i += 1) {
    const k = store.key(i);
    if (k && k.startsWith(`${PREFIX}:`)) out.push(k);
  }
  return out;
}

/** LRU 淘汰：超出 MAX_ENTRIES 时删最久未写的。 */
function evictIfNeeded(store: Storage): void {
  const keys = managedKeys(store);
  if (keys.length <= MAX_ENTRIES) return;
  const entries: Array<{ k: string; t: number }> = [];
  for (const k of keys) {
    try {
      const parsed = JSON.parse(store.getItem(k) ?? '{}') as Partial<StoredEntry>;
      entries.push({ k, t: typeof parsed.t === 'number' ? parsed.t : 0 });
    } catch {
      // 坏数据直接删
      store.removeItem(k);
    }
  }
  entries.sort((a, b) => a.t - b.t);
  const excess = keys.length - MAX_ENTRIES;
  for (let i = 0; i < excess && i < entries.length; i += 1) {
    store.removeItem(entries[i].k);
  }
}

/**
 * 读取某个 surface 的持久化值。
 *
 * 返回 `null` 表示没有存档（调用方应保持后端下发的初值）；
 * 返回 `{}` 是合法的空表单。
 */
export function loadA2uiState(
  sessionId: string | null | undefined,
  surfaceId: string,
): DataModelSnapshot | null {
  if (!sessionId || !surfaceId) return null;
  const store = safeStorage();
  if (!store) return null;
  try {
    const raw = store.getItem(storageKey(sessionId, surfaceId));
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<StoredEntry>;
    const value = parsed?.v;
    if (!value || typeof value !== 'object') return null;
    return value as DataModelSnapshot;
  } catch {
    return null;
  }
}

// 节流状态：同一 key 的连续写入合并成一次落盘
const pending = new Map<string, { v: DataModelSnapshot; timer: number }>();

function flushKey(key: string): void {
  const item = pending.get(key);
  if (!item) return;
  pending.delete(key);
  const store = safeStorage();
  if (!store) return;
  const payload: StoredEntry = { v: item.v, t: Date.now() };
  let serialized: string;
  try {
    serialized = JSON.stringify(payload);
  } catch {
    return; // 循环引用等，放弃这次
  }
  // 超限整条丢弃：半截 JSON 解析会失败，比没存更糟
  if (serialized.length > MAX_BYTES) return;
  try {
    store.setItem(key, serialized);
    evictIfNeeded(store);
  } catch {
    // 配额耗尽：淘汰一半后重试一次
    try {
      const keys = managedKeys(store);
      for (const k of keys.slice(0, Math.max(1, Math.floor(keys.length / 2)))) {
        store.removeItem(k);
      }
      store.setItem(key, serialized);
    } catch {
      /* 放弃，不影响 UI */
    }
  }
}

/**
 * 保存某个 surface 的值（节流 500ms）。
 *
 * 空快照不写盘：用户清空所有字段时删掉存档，而不是存一个 `{}`
 * —— 否则下次打开会"恢复"成一个空表单，看起来像丢了初值。
 */
export function saveA2uiState(
  sessionId: string | null | undefined,
  surfaceId: string,
  value: DataModelSnapshot,
): void {
  if (!sessionId || !surfaceId) return;
  const key = storageKey(sessionId, surfaceId);

  if (!value || Object.keys(value).length === 0) {
    const store = safeStorage();
    if (store) {
      try {
        store.removeItem(key);
      } catch {
        /* 忽略 */
      }
    }
    const item = pending.get(key);
    if (item) {
      clearTimeout(item.timer);
      pending.delete(key);
    }
    return;
  }

  const existing = pending.get(key);
  if (existing) clearTimeout(existing.timer);
  const timer = setTimeout(() => flushKey(key), THROTTLE_MS) as unknown as number;
  pending.set(key, { v: value, timer });
}

/** 立即落盘（页面卸载前调用，避免节流窗口内的数据丢失）。 */
export function flushA2uiState(): void {
  for (const key of Array.from(pending.keys())) {
    const item = pending.get(key);
    if (item) clearTimeout(item.timer);
    flushKey(key);
  }
}

/** 清掉某个会话的全部存档（删除会话时调用）。 */
export function clearA2uiState(sessionId: string): void {
  const store = safeStorage();
  if (!store) return;
  const prefix = `${PREFIX}:${sessionId}:`;
  for (const k of managedKeys(store)) {
    if (k.startsWith(prefix)) {
      try {
        store.removeItem(k);
      } catch {
        /* 忽略 */
      }
    }
  }
  for (const key of Array.from(pending.keys())) {
    if (key.startsWith(prefix)) {
      const item = pending.get(key);
      if (item) clearTimeout(item.timer);
      pending.delete(key);
    }
  }
}
