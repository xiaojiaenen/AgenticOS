/**
 * ChatMessage sub-components extracted for performance and maintainability.
 * These were previously defined inside the ChatMessage render function,
 * causing them to be recreated on every render.
 */
import React, { useEffect, useRef, useState } from 'react';
import { motion, AnimatePresence } from 'motion/react';
import { PrismLight as SyntaxHighlighter } from 'react-syntax-highlighter';
import { vscDarkPlus } from 'react-syntax-highlighter/dist/esm/styles/prism';
import python from 'react-syntax-highlighter/dist/esm/languages/prism/python';
import javascript from 'react-syntax-highlighter/dist/esm/languages/prism/javascript';
import typescript from 'react-syntax-highlighter/dist/esm/languages/prism/typescript';
import tsx from 'react-syntax-highlighter/dist/esm/languages/prism/tsx';
import jsx from 'react-syntax-highlighter/dist/esm/languages/prism/jsx';
import bash from 'react-syntax-highlighter/dist/esm/languages/prism/bash';
import json from 'react-syntax-highlighter/dist/esm/languages/prism/json';
import yaml from 'react-syntax-highlighter/dist/esm/languages/prism/yaml';
import markdown from 'react-syntax-highlighter/dist/esm/languages/prism/markdown';
import sql from 'react-syntax-highlighter/dist/esm/languages/prism/sql';
import css from 'react-syntax-highlighter/dist/esm/languages/prism/css';
import markup from 'react-syntax-highlighter/dist/esm/languages/prism/markup';
import go from 'react-syntax-highlighter/dist/esm/languages/prism/go';
import rust from 'react-syntax-highlighter/dist/esm/languages/prism/rust';
import java from 'react-syntax-highlighter/dist/esm/languages/prism/java';
import { BrainCircuit, Download, Globe, Presentation } from 'lucide-react';
import { Artifact, Message, ToolCall } from '../../types';
import { cn, copyToClipboard } from '../../lib/utils';
import { apiFetch } from '../../services/apiClient';
import { getAppConfig } from '../../services/configService';
import { useIsDark } from '../../hooks/useIsDark';
import { CopyIcon, CheckIcon, WrenchIcon, ChevronDownIcon } from '../ui/AnimatedIcons';
import { toolLabel, type ToolLabelMap, useToolLabels } from '../../hooks/useToolLabels';

SyntaxHighlighter.registerLanguage('python', python);
SyntaxHighlighter.registerLanguage('py', python);
SyntaxHighlighter.registerLanguage('javascript', javascript);
SyntaxHighlighter.registerLanguage('js', javascript);
SyntaxHighlighter.registerLanguage('typescript', typescript);
SyntaxHighlighter.registerLanguage('ts', typescript);
SyntaxHighlighter.registerLanguage('tsx', tsx);
SyntaxHighlighter.registerLanguage('jsx', jsx);
SyntaxHighlighter.registerLanguage('bash', bash);
SyntaxHighlighter.registerLanguage('sh', bash);
SyntaxHighlighter.registerLanguage('shell', bash);
SyntaxHighlighter.registerLanguage('json', json);
SyntaxHighlighter.registerLanguage('yaml', yaml);
SyntaxHighlighter.registerLanguage('yml', yaml);
SyntaxHighlighter.registerLanguage('markdown', markdown);
SyntaxHighlighter.registerLanguage('md', markdown);
SyntaxHighlighter.registerLanguage('sql', sql);
SyntaxHighlighter.registerLanguage('css', css);
SyntaxHighlighter.registerLanguage('html', markup);
SyntaxHighlighter.registerLanguage('xml', markup);
SyntaxHighlighter.registerLanguage('svg', markup);
SyntaxHighlighter.registerLanguage('go', go);
SyntaxHighlighter.registerLanguage('rust', rust);
SyntaxHighlighter.registerLanguage('java', java);

const SUPPORTED_PRISM_LANGS = new Set([
  'python', 'py', 'javascript', 'js', 'typescript', 'ts', 'tsx', 'jsx',
  'bash', 'sh', 'shell', 'json', 'yaml', 'yml', 'markdown', 'md',
  'sql', 'css', 'html', 'xml', 'svg', 'go', 'rust', 'java',
]);

let mermaidInitialized = false;

// ── Constants ──────────────────────────────────────────────────────────────

const TOOL_RESULT_PREVIEW_CHAR_LIMIT = 520;
const TOOL_RESULT_PREVIEW_LINE_LIMIT = 10;

// ── Utility functions ──────────────────────────────────────────────────────

export function normalizeToolResult(result: string): string {
  if (!result) return '';
  return result
    .replace(/(data:image\/[a-zA-Z0-9.+-]+;base64,)[A-Za-z0-9+/=\n\r]{40,}/g, '$1...')
    .replace(/(data:application\/[a-zA-Z0-9.+-]+;base64,)[A-Za-z0-9+/=\n\r]{40,}/g, '$1...');
}

export function buildToolResultPreview(result: string): { text: string; truncated: boolean } {
  if (!result) return { text: '', truncated: false };
  if (result.length <= TOOL_RESULT_PREVIEW_CHAR_LIMIT) {
    if (result.split('\n').length <= TOOL_RESULT_PREVIEW_LINE_LIMIT) return { text: result, truncated: false };
  }
  const lines = result.split('\n');
  const previewLines = lines.slice(0, TOOL_RESULT_PREVIEW_LINE_LIMIT);
  let preview = previewLines.join('\n');
  if (preview.length > TOOL_RESULT_PREVIEW_CHAR_LIMIT) {
    preview = `${preview.slice(0, TOOL_RESULT_PREVIEW_CHAR_LIMIT).trimEnd()}...`;
  } else if (lines.length > TOOL_RESULT_PREVIEW_LINE_LIMIT || result.length > preview.length) {
    preview = `${preview.trimEnd()}\n...`;
  }
  return { text: preview, truncated: true };
}

export function buildToolMetaItems(tool: ToolCall): string[] {
  const items: string[] = [];
  if (tool.sideEffect) items.push('有副作用');
  if (tool.requiresApproval) items.push('需要审批');
  if (tool.toolExecuted === false) items.push('未执行');
  if (tool.retryable) items.push('可重试');
  if (typeof tool.attempts === 'number') items.push(`尝试 ${tool.attempts} 次`);
  if (tool.errorType) items.push(`错误类型 ${tool.errorType}`);
  return items;
}

export function getActiveToolLabel(tool: ToolCall, labels?: ToolLabelMap): string {
  const { status, name } = tool;
  const display = labels ? toolLabel(name, labels) : name;
  if (status === 'approval_required') return `等待审批: ${display}`;
  if (status === 'approved') return `正在执行: ${display}`;
  if (status === 'pending') return `正在调用: ${display}`;
  if (status === 'success') return `已完成: ${display}`;
  if (status === 'error') return `执行失败: ${display}`;
  if (status === 'rejected') return `已拒绝: ${display}`;
  return display;
}

export function isToolActive(tool: ToolCall): boolean {
  return tool.status === 'pending' || tool.status === 'approved' || tool.status === 'approval_required';
}

// ── Sub-components ──────────────────────────────────────────────────────────

export const AnimatedDots = () => (
  <span className="flex items-center gap-1" aria-hidden="true">
    {[0, 1, 2].map((dot) => (
      <motion.span
        key={dot}
        className="h-1.5 w-1.5 rounded-full bg-[var(--border-strong)]"
        animate={{ y: [0, -3, 0], opacity: [0.35, 1, 0.35] }}
        transition={{ duration: 0.9, repeat: Infinity, ease: "easeInOut", delay: dot * 0.16 }}
      />
    ))}
  </span>
);

export const AssistantWaitingIndicator = ({ statusText = '正在思考' }: { statusText?: string }) => (
  <div className="flex min-w-[12rem] items-center gap-3 py-1 text-sm font-semibold text-[var(--muted-foreground)]">
    <span className="relative flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface-2)] text-[var(--muted-foreground)] shadow-inner">
      <BrainCircuit size={15} />
      <motion.span
        className="absolute -right-0.5 -top-0.5 h-2.5 w-2.5 rounded-full bg-sky-400 shadow-[0_0_0_4px_rgba(56,189,248,0.16)]"
        animate={{ scale: [0.85, 1.18, 0.85], opacity: [0.55, 1, 0.55] }}
        transition={{ duration: 1.4, repeat: Infinity, ease: "easeInOut" }}
      />
    </span>
    <span className="whitespace-nowrap">{statusText}</span>
    <AnimatedDots />
  </div>
);

export const LiveToolCall = ({ tool }: { tool: ToolCall }) => {
  const labels = useToolLabels();
  const active = isToolActive(tool);
  return (
    <motion.div
      initial={{ opacity: 0, y: -4 }}
      animate={{ opacity: 1, y: 0 }}
      className={cn(
        "flex items-center gap-2 px-3 py-2 rounded-xl text-xs font-medium border",
        active ? "border-sky-200 bg-sky-50/80 text-sky-700 dark:border-sky-500/40 dark:bg-sky-500/15 dark:text-sky-300"
          : tool.status === 'error' ? "border-rose-200 bg-rose-50/80 text-rose-600 dark:border-rose-500/40 dark:bg-rose-500/15 dark:text-rose-300"
            : "border-emerald-200 bg-emerald-50/80 text-emerald-600 dark:border-emerald-500/40 dark:bg-emerald-500/15 dark:text-emerald-300",
      )}
    >
      {active ? (
        <motion.span className="h-3.5 w-3.5 rounded-full border-2 border-sky-400 border-t-transparent" animate={{ rotate: 360 }} transition={{ duration: 0.8, repeat: Infinity, ease: "linear" }} />
      ) : (
        <WrenchIcon size={13} />
      )}
      <span className="font-mono font-semibold uppercase tracking-[0.12em] text-[10px]">{getActiveToolLabel(tool, labels)}</span>
    </motion.div>
  );
};

/** analyze_with_pandas 的导出结果：从工具结果 JSON 里提取 downloads。 */
type ExportFile = { filename: string; format?: string; size_bytes?: number };

function parseExports(result: string): ExportFile[] {
  try {
    const parsed = JSON.parse(result);
    if (!parsed || typeof parsed !== 'object' || !Array.isArray(parsed.exports)) return [];
    return parsed.exports.filter(
      (e: unknown): e is ExportFile =>
        !!e && typeof e === 'object' && typeof (e as ExportFile).filename === 'string',
    );
  } catch {
    return [];
  }
}

/** 带鉴权下载 outputs/ 下的产物文件。 */
async function downloadOutputFile(sessionId: string, filename: string): Promise<void> {
  const blob = await apiFetch<Blob>(
    `/api/v1/agent/sessions/${encodeURIComponent(sessionId)}/outputs/${encodeURIComponent(filename)}`,
    { responseType: 'blob' },
    '下载文件失败',
  );
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

export const ToolResultPreview = ({ result, isError = false, sessionId }: { result: string; isError?: boolean; sessionId?: string }) => {
  const [expanded, setExpanded] = useState(false);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const normalizedResult = normalizeToolResult(result);
  const { text: previewText, truncated } = buildToolResultPreview(normalizedResult);
  const displayedText = expanded || !truncated ? normalizedResult : previewText;
  const exports = sessionId && !isError ? parseExports(normalizedResult) : [];

  // 检测 __ECHART_JSON__ 标记，直接渲染图表
  const chartMarker = '__ECHART_JSON__';
  if (!isError && normalizedResult.includes(chartMarker)) {
    const match = normalizedResult.match(new RegExp(`${chartMarker}\\n([\\s\\S]*?)\\n${chartMarker}`));
    if (match) {
      return <EChartsBlock optionJson={match[1].trim()} />;
    }
  }

  return (
    <div className="space-y-2">
      {exports.length > 0 ? (
        <div className="flex flex-wrap gap-1.5">
          {exports.map((file) => (
            <button
              key={file.filename}
              type="button"
              title={`下载 ${file.filename}`}
              onClick={() => {
                if (!sessionId) return;
                void downloadOutputFile(sessionId, file.filename).catch((err: unknown) =>
                  setDownloadError(err instanceof Error ? err.message : '下载失败'),
                );
              }}
              className="inline-flex items-center gap-1 rounded-full border border-[var(--border-subtle)] bg-[var(--surface-1)] px-2.5 py-1 text-[10px] font-medium text-[var(--muted-foreground)] transition-colors hover:bg-[var(--surface-2)]"
            >
              <Download size={11} />
              <span className="max-w-[12rem] truncate">{file.filename}</span>
            </button>
          ))}
          {downloadError ? <span className="text-[10px] text-rose-600 dark:text-rose-400">{downloadError}</span> : null}
        </div>
      ) : null}
      <div className="relative">
        <div className={cn(
          "rounded-xl px-3 py-2 font-mono text-[11px] leading-relaxed whitespace-pre-wrap break-all max-w-full overflow-hidden",
          expanded && "max-h-[32rem] overflow-y-auto",
          isError
            ? "border border-rose-200/90 bg-rose-50/90 text-rose-700 dark:border-rose-500/40 dark:bg-rose-500/15 dark:text-rose-300"
            : "border border-[var(--border-subtle)] bg-[var(--surface-2)] text-[var(--muted-foreground)]",
        )}>
          {displayedText}
        </div>
        {!expanded && truncated && (
          <div className={cn(
            "pointer-events-none absolute inset-x-0 bottom-0 h-16 rounded-b-xl",
            isError
              ? "bg-gradient-to-t from-rose-50/95 via-rose-50/70 to-transparent dark:from-rose-950/90 dark:via-rose-950/60"
              : "bg-gradient-to-t from-[var(--surface-2)] via-[var(--surface-2)]/80 to-transparent",
          )} />
        )}
      </div>
      {truncated && (
        <button type="button" onClick={() => setExpanded(v => !v)} className={cn(
          "inline-flex items-center gap-1 rounded-full border px-2.5 py-1 text-[10px] font-semibold uppercase tracking-[0.14em] transition-colors",
          isError
            ? "border-rose-200 bg-[var(--surface-1)] text-rose-600 hover:bg-rose-50 dark:border-rose-500/40 dark:text-rose-300 dark:hover:bg-rose-500/20"
            : "border-[var(--border-subtle)] bg-[var(--surface-1)] text-[var(--muted-foreground)] hover:bg-[var(--surface-2)]",
        )}>
          <span>{expanded ? '收起结果' : '展开结果'}</span>
          <ChevronDownIcon size={12} className={cn("transition-transform duration-300", expanded && "rotate-180")} />
        </button>
      )}
    </div>
  );
};

export const MermaidChart = React.memo(({ chart }: { chart: string }) => {
  const containerRef = useRef<HTMLDivElement>(null);
  const [svgUrl, setSvgUrl] = useState<string>('');
  const [isRendering, setIsRendering] = useState(false);
  const [height, setHeight] = useState<number | 'auto'>('auto');

  useEffect(() => {
    let cancelled = false;
    import('mermaid').then((mod) => {
      if (cancelled) return;
      const mermaid = mod.default;
      if (!mermaidInitialized) {
        mermaid.initialize({ startOnLoad: false, theme: 'neutral', fontFamily: "'JetBrains Mono', ui-monospace, 'SFMono-Regular', Menlo, Consolas, 'HarmonyOS Sans SC', 'PingFang SC', 'Microsoft YaHei', sans-serif", securityLevel: 'strict' });
        mermaidInitialized = true;
      }
      const renderChart = async () => {
        if (!containerRef.current) return;
        setIsRendering(true);
        try {
          if (containerRef.current.offsetHeight > 50) setHeight(containerRef.current.offsetHeight);
          const { svg } = await mermaid.render(`mermaid-${Math.random().toString(36).slice(2, 11)}`, chart);
          if (cancelled) return;
          const url = URL.createObjectURL(new Blob([svg], { type: 'image/svg+xml' }));
          setSvgUrl(current => { if (current) URL.revokeObjectURL(current); return url; });
        } catch (e) { console.error('Mermaid render error:', e); }
        finally { if (!cancelled) { setIsRendering(false); setTimeout(() => setHeight('auto'), 100); } }
      };
      renderChart();
    });
    return () => { cancelled = true; setSvgUrl(current => { if (current) URL.revokeObjectURL(current); return ''; }); };
  }, [chart]);

  return (
    <div ref={containerRef} style={{ minHeight: height !== 'auto' ? `${height}px` : undefined }}
      className={cn("bg-[var(--surface-2)]/40 p-6 rounded-2xl border border-[var(--border-subtle)] my-2 flex justify-center overflow-x-auto transition-opacity duration-300", isRendering ? "opacity-50" : "opacity-100")}>
      {svgUrl ? <img src={svgUrl} alt="Mermaid chart" className="max-w-full" /> : null}
    </div>
  );
});

// ECharts 主题色板
const CHART_COLORS = ['#5470c6', '#91cc75', '#fac858', '#ee6666', '#73c0de', '#3ba272', '#fc8452', '#0d9488', '#fb7185'];

// 暗色下的图表配色：原色板在深色背景上对比度不足，需要整体提亮一档
const CHART_COLORS_DARK = ['#7b9ef5', '#a8dc8b', '#f5d477', '#f58f8f', '#8fd4ec', '#5cc79c', '#ffa877', '#2dd4bf', '#fb7185'];

/**
 * 图表的标题 / 提示框配色。
 *
 * 之前整套 ECharts 配色是硬编码的浅色值（`#1e293b` 标题、`rgba(255,255,255,0.96)`
 * 提示框底），暗色主题下标题变成「深色字画在深色图上」直接看不清，提示框是一块
 * 刺眼的白。ECharts 的 canvas 不吃 CSS 变量，只能在这里按主题显式给值。
 */
const CHART_TEXT_STYLE = {
  light: {
    title: '#1e293b',
    tooltipBg: 'rgba(255,255,255,0.96)',
    tooltipBorder: '#e2e8f0',
    tooltipText: '#334155',
    axis: '#94a3b8',
    splitLine: 'rgba(15,23,42,0.08)',
  },
  dark: {
    title: '#e4e4e7',
    tooltipBg: 'rgba(24,24,27,0.96)',
    tooltipBorder: '#3f3f46',
    tooltipText: '#d4d4d8',
    axis: '#71717a',
    splitLine: 'rgba(250,250,250,0.10)',
  },
} as const;

export const EChartsBlock = React.memo(({ optionJson }: { optionJson: string }) => {
  const chartRef = useRef<HTMLDivElement>(null);
  const chartInstanceRef = useRef<any>(null);
  const isDark = useIsDark();

  // table 类型渲染为 HTML 表格（提前解析成数据，保证 hooks 无条件调用，
  // 满足 rules-of-hooks：不能在条件 return 之后调用 useEffect）
  let tableData: { columns: string[]; data: Record<string, unknown>[] } | null = null;
  try {
    const parsed = JSON.parse(optionJson);
    if (parsed.columns && parsed.data) {
      tableData = parsed;
    }
  } catch { /* not JSON, ignore */ }

  useEffect(() => {
    if (tableData) return;
    if (!chartRef.current) return;

    let option: any;
    try {
      option = JSON.parse(optionJson);
    } catch {
      return;
    }

    const theme = isDark ? CHART_TEXT_STYLE.dark : CHART_TEXT_STYLE.light;

    let disposed = false;
    import('echarts').then((echartsMod) => {
      if (disposed || !chartRef.current) return;
      const echarts = echartsMod;

      // 注入主题样式
      const styledOption: any = {
        ...option,
        color: isDark ? CHART_COLORS_DARK : CHART_COLORS,
        backgroundColor: 'transparent',
        textStyle: { fontFamily: "'JetBrains Mono', ui-monospace, 'SFMono-Regular', Menlo, Consolas, 'HarmonyOS Sans SC', 'PingFang SC', 'Microsoft YaHei', sans-serif" },
        title: {
          ...option.title,
          textStyle: { fontSize: 15, fontWeight: 600, color: theme.title, ...(option.title?.textStyle || {}) },
        },
        tooltip: {
          ...option.tooltip,
          backgroundColor: theme.tooltipBg,
          borderColor: theme.tooltipBorder,
          borderWidth: 1,
          textStyle: { color: theme.tooltipText, fontSize: 13 },
          extraCssText: 'box-shadow: 0 4px 12px rgba(0,0,0,0.18); border-radius: 8px;',
        },
        grid: { left: 48, right: 24, top: 48, bottom: 32, containLabel: true, ...(option.grid || {}) },
      };

      // 容器尚未完成布局时 init 会拿到 0 尺寸并告警，延后到首帧有实际尺寸再建图
      const mount = () => {
        if (disposed || !chartRef.current) return false;
        const el = chartRef.current;
        if (el.clientWidth === 0 || el.clientHeight === 0) return false;
        chartInstanceRef.current = echarts.init(el, undefined, { renderer: 'canvas' });
        chartInstanceRef.current.setOption(styledOption);
        return true;
      };

      if (!mount()) {
        const pending = new ResizeObserver(() => {
          if (mount()) pending.disconnect();
        });
        pending.observe(chartRef.current);
        (chartInstanceRef as any)._pending = pending;
      }

      const handleResize = () => chartInstanceRef.current?.resize();
      window.addEventListener('resize', handleResize);
      const observer = new ResizeObserver(handleResize);
      if (chartRef.current) observer.observe(chartRef.current);

      // Store cleanup for the effect
      (chartInstanceRef as any)._cleanup = () => {
        window.removeEventListener('resize', handleResize);
        observer.disconnect();
        (chartInstanceRef as any)._pending?.disconnect();
        (chartInstanceRef as any)._pending = null;
        chartInstanceRef.current?.dispose();
        chartInstanceRef.current = null;
      };
    });

    return () => {
      disposed = true;
      if ((chartInstanceRef as any)._cleanup) {
        (chartInstanceRef as any)._cleanup();
        (chartInstanceRef as any)._cleanup = null;
      }
    };
  }, [optionJson, tableData]);

  if (tableData) {
    return (
      <div className="my-4 overflow-hidden rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface-1)] shadow-sm">
        <div className="overflow-x-auto">
          <table className="w-full text-sm text-left text-[var(--foreground)]">
            <thead className="text-xs text-[var(--muted-foreground)] uppercase bg-[var(--surface-2)]">
              <tr>{tableData.columns.map((col) => <th key={col} className="px-4 py-3 font-semibold whitespace-nowrap">{col}</th>)}</tr>
            </thead>
            <tbody>
              {tableData.data.map((row, i) => (
                <tr key={i} className="border-t border-[var(--border-subtle)] hover:bg-sky-50/40 dark:hover:bg-sky-500/10 transition-colors">
                  {tableData!.columns.map((col) => <td key={col} className="px-4 py-2.5 whitespace-nowrap">{String(row[col] ?? '')}</td>)}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="border-t border-[var(--border-subtle)] px-4 py-2 text-xs text-[var(--muted-foreground)]">{tableData.data.length} 行</div>
      </div>
    );
  }

  return (
    <div className="my-4 overflow-hidden rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface-1)] shadow-sm">
      <div ref={chartRef} style={{ height: 400 }} />
    </div>
  );
});

export const PptArtifactCard = ({ message, onOpenArtifact }: { message: Message; onOpenArtifact?: (artifact: Artifact) => void }) => {
  const html = message.pptArtifact?.html;
  // 只在产物就绪时显示卡片；生成中不再展示（过程由思考/工具链按序呈现）
  if (!html) return null;
  const isReady = true;
  const title = message.pptArtifact?.title || 'PPT 演示文稿';
  const slideCount = message.pptArtifact?.slideCount || 0;
  const handleOpen = () => { if (html) onOpenArtifact?.({ language: 'ppt', artifactId: message.pptArtifact?.artifactId, html, title, slideCount }); };

  return (
    <motion.div initial={{ opacity: 0, y: 8, scale: 0.98 }} animate={{ opacity: 1, y: 0, scale: 1 }}
      className="mb-3 flex w-fit max-w-[34rem] items-center gap-3 rounded-3xl border border-[var(--border-subtle)] bg-[var(--surface-1)] px-4 py-3 shadow-lg backdrop-blur-xl">
      <div className="flex h-10 w-10 flex-shrink-0 items-center justify-center rounded-2xl bg-[var(--primary)] text-[var(--primary-foreground)]">
        <Presentation size={19} />
      </div>
      <div className="min-w-0">
        <div className="truncate text-sm font-semibold text-[var(--foreground)]">{title}</div>
        <div className="mt-0.5 text-[11px] font-medium text-[var(--muted-foreground)]">{`${slideCount} 页 · 可预览和导出 PPTX`}</div>
      </div>
      {isReady && <button type="button" onClick={handleOpen} className="ml-2 flex-shrink-0 rounded-full bg-[var(--primary)] px-3 py-1.5 text-[11px] font-semibold text-[var(--primary-foreground)] transition-opacity hover:opacity-90 active:scale-95">打开 PPT</button>}
    </motion.div>
  );
};

export const WebsiteArtifactCard = ({ message, onOpenArtifact }: { message: Message; onOpenArtifact?: (artifact: Artifact) => void }) => {
  const html = message.websiteArtifact?.html;
  // 同上：只在就绪时显示卡片
  if (!html) return null;
  const isReady = true;
  const title = message.websiteArtifact?.title || 'Website';
  const slug = message.websiteArtifact?.projectSlug || '';
  const stack = message.websiteArtifact?.stack || '';
  const handleOpen = () => { if (html) onOpenArtifact?.({ language: 'website', artifactId: message.websiteArtifact?.artifactId || '', html, title, projectSlug: slug, stack, fileCount: 0 }); };

  return (
    <motion.div initial={{ opacity: 0, y: 8, scale: 0.98 }} animate={{ opacity: 1, y: 0, scale: 1 }}
      className="mb-3 flex w-fit max-w-[34rem] items-center gap-3 rounded-3xl border border-[var(--border-subtle)] bg-[var(--surface-1)] px-4 py-3 shadow-lg backdrop-blur-xl">
      <div className="flex h-10 w-10 flex-shrink-0 items-center justify-center rounded-2xl bg-[var(--primary)] text-[var(--primary-foreground)]">
        <Globe size={19} />
      </div>
      <div className="min-w-0">
        <div className="truncate text-sm font-semibold text-[var(--foreground)]">{title}</div>
        <div className="mt-0.5 text-[11px] font-medium text-[var(--muted-foreground)]">{`${stack} · ${slug}`}</div>
      </div>
      {isReady && <button type="button" onClick={handleOpen} className="ml-2 flex-shrink-0 rounded-full bg-[var(--primary)] px-3 py-1.5 text-[11px] font-semibold text-[var(--primary-foreground)] transition-opacity hover:opacity-90 active:scale-95">预览</button>}
    </motion.div>
  );
};

export const ToolTimelineStep = ({ title, state, body }: { title: string; state: 'done' | 'active' | 'idle'; body: React.ReactNode }) => (
  <div className="grid grid-cols-[1rem_1fr] gap-3">
    <div className="flex flex-col items-center">
      <div className={cn("mt-1 h-3 w-3 rounded-full border-2 transition-colors",
        state === 'done' && "border-emerald-500 bg-emerald-500",
        state === 'active' && "border-sky-500 bg-[var(--surface-1)] shadow-[0_0_0_4px_rgba(56,189,248,0.15)]",
        state === 'idle' && "border-[var(--border-subtle)] bg-[var(--surface-1)]")} />
      <div className={cn("mt-2 h-full min-h-5 w-px", state === 'done' ? "bg-emerald-300/80" : "bg-[var(--border-medium)]")} />
    </div>
    <div className="pb-3">
      <div className={cn("text-[11px] font-semibold uppercase tracking-[0.14em]",
        state === 'done' && "text-emerald-600", state === 'active' && "text-sky-600", state === 'idle' && "text-[var(--muted-foreground)]")}>{title}</div>
      <div className="mt-1 text-xs leading-relaxed text-[var(--muted-foreground)]">{body}</div>
    </div>
  </div>
);

// 递归提取 React children 中的文本内容
function extractTextFromChildren(children: any): string {
  if (children == null || children === false) return '';
  if (typeof children === 'string' || typeof children === 'number') return String(children);
  if (Array.isArray(children)) return children.map(extractTextFromChildren).join('');
  if (children.props?.children) return extractTextFromChildren(children.props.children);
  return '';
}

export const CodeBlock = ({ inline, className, children, onOpenArtifact, ...props }: any) => {
  const [isBlockCopied, setIsBlockCopied] = useState(false);
  const copyTimeoutRef = useRef<number | null>(null);
  const match = /language-(\w+)/.exec(className || '');
  const codeString = extractTextFromChildren(children).replace(/\n$/, '');
  const config = getAppConfig();

  useEffect(() => {
    return () => {
      if (copyTimeoutRef.current !== null) {
        clearTimeout(copyTimeoutRef.current);
      }
    };
  }, []);

  if (!inline && match && match[1] === 'mermaid' && config.enableMermaid) return <MermaidChart chart={codeString} />;
  if (!inline && match && match[1] === 'echarts') return <EChartsBlock optionJson={codeString} />;

  const handleBlockCopy = async () => {
    if (copyTimeoutRef.current !== null) clearTimeout(copyTimeoutRef.current);
    await copyToClipboard(codeString);
    setIsBlockCopied(true);
    copyTimeoutRef.current = window.setTimeout(() => setIsBlockCopied(false), 2000);
  };

  if (!inline && match) {
    if (match[1] === 'widget') {
      try {
        const widgetData = JSON.parse(codeString);
        if (widgetData.type === 'weather') {
          return (
            <div className="bg-gradient-to-br from-blue-400 to-cyan-300 rounded-3xl p-6 text-white my-4 w-72 transform hover:scale-[1.02] transition-transform">
              <div className="flex justify-between items-start mb-4">
                <div><div className="text-sm font-semibold opacity-80 uppercase tracking-widest">{widgetData.data.city}</div><div className="text-5xl font-display font-semibold mt-1 tracking-tighter">{widgetData.data.temp}</div></div>
                <div className="text-5xl drop-shadow-lg">{widgetData.data.icon}</div>
              </div>
              <div className="mt-2 text-base font-semibold bg-[var(--surface-1)]/20 backdrop-blur-md px-3 py-1 rounded-full w-fit">{widgetData.data.condition}</div>
            </div>
          );
        }
      } catch { /* fallback to code block */ }
    }

    const isArtifactable = ['html', 'svg'].includes(match[1]) && config.enableArtifacts;

    return (
      <div className="relative group my-4 overflow-hidden rounded-xl border border-[#27272a] bg-[#0d0d0c]">
        <div className="flex items-center border-b border-white/10 px-4 py-2">
          <div className="font-mono text-[11px] font-medium text-[#a1a1aa] select-none">{match[1]}</div>
          <div className="ml-auto flex items-center gap-3">
            {isArtifactable && onOpenArtifact && (
              <button onClick={() => onOpenArtifact({ code: codeString, language: match[1] as 'html' | 'svg' })} className="flex items-center gap-1.5 text-[11px] font-medium text-[#a1a1aa] transition-colors hover:text-white">
                <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7"/></svg><span>预览</span>
              </button>
            )}
            <button type="button" onClick={handleBlockCopy} aria-label={isBlockCopied ? '已复制代码' : '复制代码'} className="flex items-center justify-center rounded-md p-1.5 text-[#a1a1aa] transition-colors hover:bg-[var(--surface-1)]/10 hover:text-white" title={isBlockCopied ? '已复制' : '复制代码'}>
              <AnimatePresence mode="wait" initial={false}>
                {isBlockCopied ? <motion.div key="ok" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}><CheckIcon size={13} className="text-emerald-400" /></motion.div>
                  : <motion.div key="copy" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}><CopyIcon size={13} /></motion.div>}
              </AnimatePresence>
            </button>
          </div>
        </div>
        <div className="max-w-full overflow-x-auto text-sm">
          <SyntaxHighlighter style={vscDarkPlus} language={SUPPORTED_PRISM_LANGS.has(match[1].toLowerCase()) ? match[1].toLowerCase() : 'text'} PreTag="div" customStyle={{ margin: 0, padding: '1rem 1.1rem', background: 'transparent', fontSize: '13px', lineHeight: '1.7' }} {...props}>
            {codeString}
          </SyntaxHighlighter>
        </div>
      </div>
    );
  }
  return <code className={cn("bg-[var(--surface-2)] text-[var(--foreground)] px-1 py-0.5 rounded text-[0.9em] font-mono", className)} {...props}>{children}</code>;
};

// ── Table components (extracted from render) ──────────────────────────────

export const MarkdownTable = ({ children }: { children: React.ReactNode }) => (
  <div className="my-4 overflow-hidden rounded-xl border border-[var(--border-medium)] bg-[var(--surface-1)]">
    <div className="visible-scrollbar overflow-x-auto">
      <table className="w-max min-w-full border-collapse text-left text-[13px] text-[var(--foreground)]">{children}</table>
    </div>
  </div>
);

export const MarkdownTableHead = ({ children }: { children: React.ReactNode }) => (
  <thead className="bg-[var(--surface-3)] text-[var(--muted-foreground)]">{children}</thead>
);

export const MarkdownTableRow = ({ children }: { children: React.ReactNode }) => (
  <tr className="border-b border-[var(--border-subtle)] transition-colors even:bg-[var(--surface-2)]/70 hover:bg-[var(--surface-2)] last:border-b-0">{children}</tr>
);

// ── Slide Preview Strip ──────────────────────────────────────────────────

function extractSvgPreviews(toolCalls?: ToolCall[]): { slideNum: number; svg: string }[] {
  if (!toolCalls) return [];
  const previews: { slideNum: number; svg: string }[] = [];
  for (const tool of toolCalls) {
    if (tool.name !== 'save_slide' || !tool.result) continue;
    const match = tool.result.match(/<svg_preview>([\s\S]*?)<\/svg_preview>/);
    if (match) {
      const svg = match[1];
      const slideMatch = tool.result.match(/第\s*(\d+)\s*页/);
      const slideNum = slideMatch ? parseInt(slideMatch[1], 10) : previews.length + 1;
      previews.push({ slideNum, svg });
    }
  }
  return previews.sort((a, b) => a.slideNum - b.slideNum);
}

export const SlidePreviewStrip = ({ message }: { message: Message }) => {
  const previews = extractSvgPreviews(message.toolCalls);
  if (previews.length === 0) return null;
  const themeVars = {
    '--bg': '#ffffff', '--bg-soft': '#f8fafc', '--surface': '#f1f5f9',
    '--surface-2': '#e2e8f0', '--border': '#e2e8f0', '--border-strong': '#cbd5e1',
    '--text-1': '#0f172a', '--text-2': '#475569', '--text-3': '#94a3b8',
    '--accent': '#2563eb', '--accent-2': '#0d9488', '--accent-3': '#0891b2',
    '--good': '#16a34a', '--warn': '#d97706', '--bad': '#dc2626',
  } as React.CSSProperties;
  return (
    <motion.div initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} className="mb-3 w-full max-w-[42rem]">
      <div className="mb-2 flex items-center gap-2 text-[10px] font-semibold uppercase tracking-widest text-[var(--muted-foreground)]">
        <Presentation size={12} className="text-[var(--muted-foreground)]" />
        <span>幻灯片预览 ({previews.length} 页)</span>
      </div>
      <div className="flex gap-2 overflow-x-auto pb-2">
        {previews.map(({ slideNum, svg }) => (
          <div key={slideNum} className="flex-shrink-0">
            <div className="relative w-40 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-1)] shadow-sm overflow-hidden hover:shadow-md transition-shadow" style={themeVars}>
              <div className="aspect-[16/9] overflow-hidden" dangerouslySetInnerHTML={{ __html: svg.replace(/<svg/, '<svg style="width:100%;height:100%"') }} />
              <div className="absolute bottom-0 inset-x-0 bg-gradient-to-t from-black/40 to-transparent px-2 py-1.5">
                <span className="text-[10px] font-semibold text-white">第 {slideNum} 页</span>
              </div>
            </div>
          </div>
        ))}
      </div>
    </motion.div>
  );
};
