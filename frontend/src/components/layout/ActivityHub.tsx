/**
 * 全局轻量任务状态中心（ActivityHub）—— 替代原重型灵动岛引擎。
 *
 * 设计特性：
 * 1. 空闲零打扰：无后台运行、上传、导出、部署或提醒时完全隐藏，不占视口、零 CPU/rAF 空转；
 * 2. 高性能精准订阅：不订阅全量 sessions 数组和输入框内容，消除打字/流式帧重渲染；
 * 3. 多任务并发聚合：同一时刻可同时展开查看 AI 运行、文件上传进度、PPT 导出耗时、网站部署阶段；
 * 4. 零坐标碰撞：固定于右上角安全区域（避让正中搜索框/报错条及右上角侧栏按钮），纯 GPU transform/opacity 动效。
 */
import React, { useEffect, useMemo, useState } from 'react';
import {
  AlertCircle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  FileSpreadsheet,
  Globe,
  Layers,
  Loader2,
  Sparkles,
  Square,
  Upload,
  X,
} from 'lucide-react';
import { useReducedMotion } from 'motion/react';
import { cn } from '@/lib/utils';
import { useChatStore } from '@/stores/chatStore';
import {
  useActivityNoticeStore,
  useFileUploadStore,
  usePptExportStore,
  useRunControlStore,
  useSiteDeployStore,
} from '@/stores/activityStores';

const PHASE_META: Record<string, { label: string; toneClass: string; barClass: string; weight: number }> = {
  thinking: { label: '正在思考', toneClass: 'text-teal-600 dark:text-teal-400', barClass: 'bg-teal-500', weight: 0.2 },
  streaming: { label: '正在回复', toneClass: 'text-teal-600 dark:text-teal-400', barClass: 'bg-teal-500', weight: 0.6 },
  generating_ppt: { label: '生成 PPT', toneClass: 'text-teal-500 dark:text-teal-400', barClass: 'bg-teal-500', weight: 0.4 },
  rendering_ppt: { label: '渲染预览', toneClass: 'text-teal-500 dark:text-teal-400', barClass: 'bg-teal-500', weight: 0.85 },
  rendering_website: { label: '构建网站', toneClass: 'text-emerald-500 dark:text-emerald-400', barClass: 'bg-emerald-500', weight: 0.85 },
};

const DEPLOY_STAGE_MAP: Record<string, { label: string; step: number; error?: boolean }> = {
  pending: { label: '等待审批', step: 1 },
  approved: { label: '已批准构建', step: 2 },
  deploying: { label: '正在打包', step: 3 },
  deployed: { label: '已上线', step: 4 },
  failed: { label: '构建失败', step: 4, error: true },
  rejected: { label: '已拒绝', step: 4, error: true },
  cancelled: { label: '已取消', step: 4 },
};

const formatMb = (bytes: number) => `${(bytes / (1024 * 1024)).toFixed(1)} MB`;

/** 仅在导出任务活跃时按秒更新耗时，后台标签页自动暂停。 */
const ElapsedSeconds: React.FC<{ startedAt: number }> = ({ startedAt }) => {
  const [sec, setSec] = useState(() => Math.max(0, Math.floor((Date.now() - startedAt) / 1000)));
  useEffect(() => {
    const update = () => {
      if (document.visibilityState === 'hidden') return;
      setSec(Math.max(0, Math.floor((Date.now() - startedAt) / 1000)));
    };
    const id = window.setInterval(update, 1000);
    document.addEventListener('visibilitychange', update);
    return () => {
      window.clearInterval(id);
      document.removeEventListener('visibilitychange', update);
    };
  }, [startedAt]);
  return <span className="tabular-nums font-mono">{sec}s</span>;
};

export const ActivityHub: React.FC = () => {
  const prefersReducedMotion = useReducedMotion();
  const [expanded, setExpanded] = useState(false);

  // 精确切片订阅：不订阅 sessions 文本或 inputValue
  const phase = useChatStore((s) => s.runStatus.phase);
  const runLabel = useChatStore((s) => s.runStatus.label);
  const step = useChatStore((s) => s.runStatus.step);
  const maxSteps = useChatStore((s) => s.runStatus.maxSteps);
  const activeAgentName = useChatStore((s) => {
    const cur = s.sessions.find((item) => item.id === s.currentSessionId);
    return cur?.agentName ?? '智能体';
  });

  const stopRun = useRunControlStore((s) => s.stop);
  const uploadFiles = useFileUploadStore((s) => s.files);
  const cancelUpload = useFileUploadStore((s) => s.cancel);
  const exportJob = usePptExportStore((s) => s.job);
  const deployJobsMap = useSiteDeployStore((s) => s.jobs);
  const dismissDeploy = useSiteDeployStore((s) => s.dismiss);
  const notices = useActivityNoticeStore((s) => s.notices);
  const dismissNotice = useActivityNoticeStore((s) => s.dismiss);

  const isRunning = phase !== 'idle' && phase !== 'done' && phase !== 'error';
  const deployJobs = useMemo(
    () => Object.values(deployJobsMap).filter((j) => j.status !== 'cancelled'),
    [deployJobsMap],
  );
  const hasUpload = Boolean(uploadFiles && uploadFiles.length > 0);
  const hasExport = Boolean(exportJob);

  const activeTaskCount =
    (isRunning ? 1 : 0) +
    (hasUpload ? 1 : 0) +
    (hasExport ? 1 : 0) +
    deployJobs.length +
    notices.length;

  useEffect(() => {
    if (activeTaskCount === 0 && expanded) {
      setExpanded(false);
    }
  }, [activeTaskCount, expanded]);

  const uploadStats = useMemo(() => {
    if (!uploadFiles || uploadFiles.length === 0) return null;
    const total = uploadFiles.reduce((acc, f) => acc + f.total, 0);
    const loaded = uploadFiles.reduce((acc, f) => acc + f.loaded, 0);
    const pct = total > 0 ? Math.min(100, Math.round((loaded / total) * 100)) : 0;
    return { count: uploadFiles.length, total, loaded, pct };
  }, [uploadFiles]);

  if (activeTaskCount === 0) return null;

  const phaseMeta = PHASE_META[phase] ?? {
    label: runLabel || '处理中',
    toneClass: 'text-teal-600 dark:text-teal-400',
    barClass: 'bg-teal-500',
    weight: 0.35,
  };
  const stepProgress =
    step && maxSteps ? Math.min(0.95, phaseMeta.weight + (step / maxSteps) * (1 - phaseMeta.weight)) : phaseMeta.weight;

  // 决定主胶囊摘要（优先级：上传 > 运行中 > PPT导出 > 部署 > 提醒）
  let summaryIcon: React.ReactNode = <Sparkles className="h-3.5 w-3.5 text-teal-500" />;
  let summaryText = '后台处理中';

  if (uploadStats) {
    summaryIcon = <Upload className="h-3.5 w-3.5 text-sky-500" />;
    summaryText = `上传 ${uploadStats.pct}%`;
  } else if (isRunning) {
    summaryIcon = (
      <Loader2
        className={cn('h-3.5 w-3.5', phaseMeta.toneClass, 'animate-spin')}
      />
    );
    summaryText = step && maxSteps ? `${phaseMeta.label} ${step}/${maxSteps}` : phaseMeta.label;
  } else if (exportJob) {
    summaryIcon = (
      <FileSpreadsheet
        className={cn('h-3.5 w-3.5 text-teal-500', !prefersReducedMotion && 'animate-pulse')}
      />
    );
    summaryText = '导出 PPTX';
  } else if (deployJobs.length > 0) {
    const top = deployJobs[0];
    const st = DEPLOY_STAGE_MAP[top.status] ?? DEPLOY_STAGE_MAP.pending;
    summaryIcon = st.error ? (
      <AlertCircle className="h-3.5 w-3.5 text-rose-500" />
    ) : top.status === 'deployed' ? (
      <CheckCircle2 className="h-3.5 w-3.5 text-emerald-500" />
    ) : (
      <Globe className="h-3.5 w-3.5 text-emerald-500" />
    );
    summaryText = `站点${st.label}`;
  } else if (notices.length > 0) {
    const n = notices[0];
    summaryIcon =
      n.kind === 'run_error' ? (
        <AlertCircle className="h-3.5 w-3.5 text-rose-500" />
      ) : n.kind === 'run_done' ? (
        <CheckCircle2 className="h-3.5 w-3.5 text-emerald-500" />
      ) : (
        <Layers className="h-3.5 w-3.5 text-teal-500" />
      );
    summaryText = n.title;
  }

  return (
    <div
      className="fixed top-3 left-1/2 z-[35] flex -translate-x-1/2 flex-col items-center gap-2"
      role="region"
      aria-label="后台任务与状态"
    >
      {/* 主聚合胶囊 */}
      <button
        type="button"
        onClick={() => setExpanded((v) => !v)}
        aria-expanded={expanded}
        className={cn(
          'relative inline-flex h-9 items-center gap-2 overflow-hidden rounded-full border border-[var(--border-subtle)] bg-[var(--surface-1)]/92 px-3.5 text-xs font-medium text-[var(--foreground)] shadow-md backdrop-blur-md',
          !prefersReducedMotion && 'transition-transform duration-150 active:scale-[0.98]',
          'hover:border-[var(--border-strong)] hover:bg-[var(--surface-1)]',
          isRunning && !prefersReducedMotion && 'aos-status-breathe border-teal-500/40',
        )}
      >
        {summaryIcon}
        <span className={cn('max-w-[160px] truncate tabular-nums', isRunning && 'text-teal-700 dark:text-teal-300')}>{summaryText}</span>
        {/* 运行中在胶囊下缘铺一条流光进度，静止画面也能一眼看出「还在跑」 */}
        {isRunning && (
          <span className="pointer-events-none absolute inset-x-0 bottom-0 h-[2px] bg-teal-500/15">
            <span
              className={cn(
                'block h-full rounded-full bg-teal-500',
                !prefersReducedMotion && 'aos-progress-sheen',
              )}
              style={{ width: `${Math.round(stepProgress * 100)}%` }}
            />
          </span>
        )}
        {exportJob && !uploadStats && !isRunning && (
          <span className="text-[11px] text-[var(--muted-foreground)]">
            <ElapsedSeconds startedAt={exportJob.startedAt} />
          </span>
        )}
        {activeTaskCount > 1 && (
          <span className="inline-flex h-4 min-w-[16px] items-center justify-center rounded-full bg-[var(--primary)] px-1 text-[10px] font-semibold text-[var(--primary-foreground)]">
            {activeTaskCount}
          </span>
        )}
        {expanded ? (
          <ChevronUp className="h-3.5 w-3.5 text-[var(--muted-foreground)]" />
        ) : (
          <ChevronDown className="h-3.5 w-3.5 text-[var(--muted-foreground)]" />
        )}
      </button>

      {/* 展开任务面板 */}
      {expanded && (
        <div
          className={cn(
            'w-[min(92vw,340px)] rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface-1)]/96 p-3 text-xs shadow-xl backdrop-blur-xl',
            !prefersReducedMotion && 'animate-in fade-in-0 zoom-in-95 duration-150',
          )}
        >
          <div className="mb-2 flex items-center justify-between border-b border-[var(--border-subtle)] pb-2">
            <span className="font-semibold text-[var(--foreground)]">实时任务与通知</span>
            <button
              type="button"
              onClick={() => setExpanded(false)}
              aria-label="收起任务面板"
              className="rounded-md p-1 text-[var(--muted-foreground)] hover:bg-[var(--surface-2)] hover:text-[var(--foreground)]"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>

          <div className="flex flex-col gap-2.5">
            {/* 1. AI 运行 */}
            {isRunning && (
              <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-2)]/70 p-2.5">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex min-w-0 items-center gap-2">
                    <Loader2
                      className={cn('h-3.5 w-3.5 shrink-0', phaseMeta.toneClass, 'animate-spin')}
                    />
                    <span className="truncate font-medium text-[var(--foreground)]">
                      {activeAgentName} · {phaseMeta.label}
                    </span>
                  </div>
                  {step && maxSteps ? (
                    <span className="shrink-0 font-mono text-[11px] text-[var(--muted-foreground)] tabular-nums">
                      {step}/{maxSteps}
                    </span>
                  ) : null}
                </div>
                <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-[var(--surface-3)]">
                  <div
                    className={cn('h-full rounded-full transition-transform duration-300', phaseMeta.barClass, !prefersReducedMotion && 'aos-progress-sheen')}
                    style={{ width: '100%', transformOrigin: 'left', transform: `scaleX(${stepProgress})` }}
                  />
                </div>
                {stopRun && (
                  <div className="mt-2 flex justify-end">
                    <button
                      type="button"
                      onClick={stopRun}
                      className="inline-flex items-center gap-1 rounded-lg border border-rose-200 bg-rose-50 px-2 py-1 text-[11px] font-medium text-rose-600 hover:bg-rose-100 dark:border-rose-500/30 dark:bg-rose-500/15 dark:text-rose-300"
                    >
                      <Square className="h-2.5 w-2.5 fill-current" />
                      停止生成
                    </button>
                  </div>
                )}
              </div>
            )}

            {/* 2. 文件上传 */}
            {uploadStats && (
              <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-2)]/70 p-2.5">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex min-w-0 items-center gap-2">
                    <Upload className="h-3.5 w-3.5 shrink-0 text-sky-500" />
                    <span className="truncate font-medium text-[var(--foreground)]">
                      正在上传 {uploadStats.count} 个文件
                    </span>
                  </div>
                  <span className="shrink-0 font-mono text-[11px] text-[var(--foreground)] tabular-nums">
                    {uploadStats.pct}%
                  </span>
                </div>
                <div className="mt-1 flex items-center justify-between text-[11px] text-[var(--muted-foreground)]">
                  <span className="font-mono tabular-nums">
                    {formatMb(uploadStats.loaded)} / {formatMb(uploadStats.total)}
                  </span>
                  <button
                    type="button"
                    onClick={cancelUpload}
                    className="text-rose-500 hover:underline dark:text-rose-400"
                  >
                    取消
                  </button>
                </div>
                <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-[var(--surface-3)]">
                  <div
                    className="h-full rounded-full bg-sky-500 transition-transform duration-150"
                    style={{ width: '100%', transformOrigin: 'left', transform: `scaleX(${uploadStats.pct / 100})` }}
                  />
                </div>
              </div>
            )}

            {/* 3. PPTX 导出 */}
            {exportJob && (
              <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-2)]/70 p-2.5">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex min-w-0 items-center gap-2">
                    <FileSpreadsheet className="h-3.5 w-3.5 shrink-0 text-teal-500" />
                    <span className="truncate font-medium text-[var(--foreground)]">{exportJob.title}</span>
                  </div>
                  <span className="shrink-0 text-[11px] text-[var(--muted-foreground)]">
                    <ElapsedSeconds startedAt={exportJob.startedAt} />
                  </span>
                </div>
                <p className="mt-1 text-[11px] text-[var(--muted-foreground)]">正在服务端生成原生 .pptx…</p>
                <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-[var(--surface-3)]">
                  <div
                    className={cn(
                      'h-full w-1/3 rounded-full bg-teal-500',
                      !prefersReducedMotion && 'aos-indeterminate-bar',
                    )}
                  />
                </div>
              </div>
            )}

            {/* 4. 网站部署追踪 */}
            {deployJobs.map((job) => {
              const stage = DEPLOY_STAGE_MAP[job.status] ?? DEPLOY_STAGE_MAP.pending;
              return (
                <div
                  key={job.slug}
                  className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-2)]/70 p-2.5"
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex min-w-0 items-center gap-2">
                      <Globe
                        className={cn(
                          'h-3.5 w-3.5 shrink-0',
                          stage.error ? 'text-rose-500' : 'text-emerald-500',
                        )}
                      />
                      <span className="truncate font-medium text-[var(--foreground)]">{job.slug}</span>
                    </div>
                    <div className="flex items-center gap-1.5">
                      <span className="text-[11px] text-[var(--muted-foreground)]">{stage.label}</span>
                      {(job.status === 'deployed' || stage.error) && (
                        <button
                          type="button"
                          onClick={() => dismissDeploy(job.slug)}
                          aria-label={`关闭 ${job.slug} 部署提示`}
                          className="rounded p-0.5 text-[var(--muted-foreground)] hover:bg-[var(--surface-3)]"
                        >
                          <X className="h-3 w-3" />
                        </button>
                      )}
                    </div>
                  </div>
                  <div className="mt-2 grid grid-cols-4 gap-1">
                    {[1, 2, 3, 4].map((idx) => (
                      <span
                        key={idx}
                        className={cn(
                          'h-1 rounded-full',
                          idx <= stage.step
                            ? stage.error
                              ? 'bg-rose-500'
                              : 'bg-emerald-500'
                            : 'bg-[var(--surface-3)]',
                        )}
                      />
                    ))}
                  </div>
                </div>
              );
            })}

            {/* 5. 离散通知（上下文压缩 / 完成 / 报错） */}
            {notices.map((n) => (
              <div
                key={n.id}
                className={cn(
                  'rounded-xl border p-2.5',
                  n.kind === 'run_error'
                    ? 'border-rose-200 bg-rose-50/70 dark:border-rose-500/30 dark:bg-rose-500/10'
                    : n.kind === 'context_compressed'
                      ? 'border-teal-200 bg-teal-50/70 dark:border-teal-500/30 dark:bg-teal-500/10'
                      : 'border-emerald-200 bg-emerald-50/70 dark:border-emerald-500/30 dark:bg-emerald-500/10',
                )}
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="font-medium text-[var(--foreground)]">{n.title}</div>
                    {n.detail && (
                      <p className="mt-0.5 line-clamp-2 text-[11px] text-[var(--muted-foreground)]">{n.detail}</p>
                    )}
                  </div>
                  <button
                    type="button"
                    onClick={() => dismissNotice(n.id)}
                    aria-label="关闭通知"
                    className="rounded p-0.5 text-[var(--muted-foreground)] hover:bg-black/5 dark:hover:bg-white/10"
                  >
                    <X className="h-3 w-3" />
                  </button>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
};
