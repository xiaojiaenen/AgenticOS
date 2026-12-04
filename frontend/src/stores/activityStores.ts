/**
 * 全局异步任务状态中心 Stores（替代原灵动岛分散 store）。
 *
 * 设计原则：
 * - 单一事实源：不随面板卸载丢失进度（如网站发布状态按 slug 持久保留）；
 * - 零高频全量订阅：仅存放离散的任务状态、进度与控制句柄；
 * - 可控取消：支持注册上传 Abort 回调与运行停止回调。
 */
import { create } from 'zustand';
import type { DeployStatus } from '@/services/websiteService';

// ── 1. 文件上传进度与取消 ───────────────────────────────────────────────

export interface UploadFileJob {
  name: string;
  total: number;
  loaded: number;
}

interface FileUploadState {
  files: UploadFileJob[] | null;
  abortAll: (() => void) | null;
  begin: (files: { name: string; total: number }[], abortAll?: () => void) => void;
  setAbort: (abortAll: (() => void) | null) => void;
  setProgress: (index: number, fraction: number) => void;
  cancel: () => void;
  finish: () => void;
}

export const useFileUploadStore = create<FileUploadState>((set, get) => ({
  files: null,
  abortAll: null,
  begin: (files, abortAll) =>
    set({
      files: files.map((f) => ({ name: f.name, total: Math.max(1, f.total), loaded: 0 })),
      abortAll: abortAll ?? null,
    }),
  setAbort: (abortAll) => set({ abortAll }),
  setProgress: (index, fraction) =>
    set((s) => {
      if (!s.files || index >= s.files.length) return s;
      const clamped = Math.max(0, Math.min(1, fraction));
      const files = [...s.files];
      files[index] = {
        ...files[index],
        loaded: Math.round(files[index].total * clamped),
      };
      return { files };
    }),
  cancel: () => {
    const abort = get().abortAll;
    set({ files: null, abortAll: null });
    abort?.();
  },
  finish: () => set({ files: null, abortAll: null }),
}));

// ── 2. PPT 导出任务 ──────────────────────────────────────────────────────

export interface ExportJob {
  title: string;
  startedAt: number;
}

interface PptExportState {
  job: ExportJob | null;
  begin: (title: string) => void;
  finish: () => void;
}

export const usePptExportStore = create<PptExportState>((set) => ({
  job: null,
  begin: (title) => set({ job: { title, startedAt: Date.now() } }),
  finish: () => set({ job: null }),
}));

// ── 3. 网站发布任务（按 slug 持久保留，不随面板关闭丢失）────────────────

export interface DeployJob {
  slug: string;
  status: DeployStatus;
  deployUrl?: string | null;
  updatedAt: number;
}

interface SiteDeployState {
  /** 当前全局追踪的活跃/近期部署任务（按 slug 索引） */
  jobs: Record<string, DeployJob>;
  /** 兼容视图：最近更新的一个非空任务 */
  job: DeployJob | null;
  begin: (slug: string, status: DeployStatus, deployUrl?: string | null) => void;
  setStatus: (slugOrStatus: string, maybeStatus?: DeployStatus, deployUrl?: string | null) => void;
  dismiss: (slug: string) => void;
  finish: (slug?: string) => void;
}

const pickActiveJob = (jobs: Record<string, DeployJob>): DeployJob | null => {
  const list = Object.values(jobs).sort((a, b) => b.updatedAt - a.updatedAt);
  return list[0] ?? null;
};

export const useSiteDeployStore = create<SiteDeployState>((set) => ({
  jobs: {},
  job: null,
  begin: (slug, status, deployUrl) =>
    set((s) => {
      const next: Record<string, DeployJob> = {
        ...s.jobs,
        [slug]: { slug, status, deployUrl: deployUrl ?? s.jobs[slug]?.deployUrl ?? null, updatedAt: Date.now() },
      };
      return { jobs: next, job: pickActiveJob(next) };
    }),
  setStatus: (slugOrStatus, maybeStatus, deployUrl) =>
    set((s) => {
      // 兼容旧 1 参数调用 setStatus(status) 与新 2 参数调用 setStatus(slug, status)
      const slug = maybeStatus !== undefined ? slugOrStatus : s.job?.slug;
      const status = (maybeStatus !== undefined ? maybeStatus : slugOrStatus) as DeployStatus;
      if (!slug) return s;
      const prev = s.jobs[slug];
      const next: Record<string, DeployJob> = {
        ...s.jobs,
        [slug]: {
          slug,
          status,
          deployUrl: deployUrl !== undefined ? deployUrl : prev?.deployUrl ?? null,
          updatedAt: Date.now(),
        },
      };
      return { jobs: next, job: pickActiveJob(next) };
    }),
  dismiss: (slug) =>
    set((s) => {
      const next = { ...s.jobs };
      delete next[slug];
      return { jobs: next, job: pickActiveJob(next) };
    }),
  finish: (slug) =>
    set((s) => {
      if (!slug) return { jobs: {}, job: null };
      const next = { ...s.jobs };
      delete next[slug];
      return { jobs: next, job: pickActiveJob(next) };
    }),
}));

// ── 4. 对话运行控制桥 ────────────────────────────────────────────────────

interface RunControlState {
  stop: (() => void) | null;
  register: (stop: () => void) => void;
  clear: () => void;
}

export const useRunControlStore = create<RunControlState>((set) => ({
  stop: null,
  register: (stop) => set({ stop }),
  clear: () => set({ stop: null }),
}));

// ── 5. 离散活动提醒（上下文压缩 / 后台完成 / 运行异常）──────────────────

export type ActivityNoticeKind = 'context_compressed' | 'run_done' | 'run_error';

export interface ActivityNotice {
  id: string;
  kind: ActivityNoticeKind;
  title: string;
  detail?: string;
  createdAt: number;
}

interface ActivityNoticeState {
  notices: ActivityNotice[];
  push: (notice: Omit<ActivityNotice, 'id' | 'createdAt'>, ttlMs?: number) => void;
  dismiss: (id: string) => void;
  clear: () => void;
}

const noticeTimers = new Map<string, number>();

export const useActivityNoticeStore = create<ActivityNoticeState>((set) => ({
  notices: [],
  push: (notice, ttlMs = 6000) => {
    const id = `${notice.kind}-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
    const entry: ActivityNotice = { ...notice, id, createdAt: Date.now() };
    set((s) => ({
      notices: [entry, ...s.notices.filter((n) => n.kind !== notice.kind)].slice(0, 3),
    }));
    if (ttlMs > 0 && typeof window !== 'undefined') {
      const timer = window.setTimeout(() => {
        noticeTimers.delete(id);
        set((s) => ({ notices: s.notices.filter((n) => n.id !== id) }));
      }, ttlMs);
      noticeTimers.set(id, timer);
    }
  },
  dismiss: (id) => {
    const timer = noticeTimers.get(id);
    if (timer !== undefined) {
      window.clearTimeout(timer);
      noticeTimers.delete(id);
    }
    set((s) => ({ notices: s.notices.filter((n) => n.id !== id) }));
  },
  clear: () => {
    for (const timer of noticeTimers.values()) window.clearTimeout(timer);
    noticeTimers.clear();
    set({ notices: [] });
  },
}));
