/**
 * 产物库面板：把整个会话产生的产物按类型摊开，点一条即可在预览区打开。
 *
 * 与单条消息上的产物卡不同 —— 这里回答「这一共做了哪些东西」，
 * 支持 PPT / 网站 / 文档 / 表格 / 图片几类，并可按标签筛选。
 * 数据全部来自消息快照（离线缓存也有），不额外请求后端。
 */
import * as React from 'react';
import { FileImage, FileSpreadsheet, FileText, Globe, Presentation, FolderOpen } from 'lucide-react';
import { cn } from '../../lib/utils';
import { getSessionArtifacts } from '../../services/agentService';
import { useChatStore } from '../../stores/chatStore';
import { collectOutputTabs } from './tabs';
import type { Artifact, Message } from '../../types';
import type { SessionPanelProps } from './types';

type Kind = 'all' | 'ppt' | 'website' | 'document' | 'sheet' | 'image' | 'file';

const FILTERS: Array<{ id: Kind; label: string; Icon: typeof Globe }> = [
  { id: 'all', label: '全部', Icon: Globe },
  { id: 'ppt', label: 'PPT', Icon: Presentation },
  { id: 'website', label: '网站', Icon: Globe },
  { id: 'document', label: '文档', Icon: FileText },
  { id: 'sheet', label: '表格', Icon: FileSpreadsheet },
  { id: 'image', label: '图片', Icon: FileImage },
  { id: 'file', label: '文件', Icon: FolderOpen },
];

type Entry = {
  key: string;
  kind: Exclude<Kind, 'all'>;
  title: string;
  meta: string;
  /** 能直接从消息快照恢复的产物；文档/表格快照不进缓存，交给现签/回源 */
  artifact?: Artifact;
  /** 工作区文件产物：点击在侧栏开 output tab，而不是 setArtifact */
  outputTabId?: string;
};

function collect(messages: Message[], sessionId: string): Entry[] {
  const out: Entry[] = [];
  const seen = new Set<string>();
  const push = (kind: Entry['kind'], id: string, title: string, meta: string, artifact?: Artifact) => {
    const key = `${kind}:${id}`;
    if (seen.has(key)) return;
    seen.add(key);
    out.push({ key, kind, title: title || '未命名产物', meta, artifact });
  };

  messages.forEach((m, i) => {
    if (m.pptArtifact?.status === 'ready') {
      push('ppt', m.pptArtifact.artifactId ?? `ppt-${i}`, m.pptArtifact.title ?? '演示文稿',
        `${m.pptArtifact.slideCount ?? 0} 页`, m.pptArtifact.html
          ? { language: 'ppt', artifactId: m.pptArtifact.artifactId, html: m.pptArtifact.html, title: m.pptArtifact.title ?? '', slideCount: m.pptArtifact.slideCount ?? 0, theme: m.pptArtifact.theme, sessionId }
          : undefined);
    }
    if (m.websiteArtifact?.status === 'ready') {
      // 即使缓存里 HTML 被剥离也要构造 artifact 快照（只带 projectSlug/stack）：
      // 点击后 WebsiteArtifactPanel 会现签预览 URL；此前没有 artifact → 点击
      // 落到空日志 tab，用户感知为「点了没反应」。
      push('website', m.websiteArtifact.artifactId ?? `web-${i}`, m.websiteArtifact.title ?? '网站',
        m.websiteArtifact.stack || '网站预览',
        { language: 'website', artifactId: m.websiteArtifact.artifactId ?? '', html: m.websiteArtifact.html ?? '', title: m.websiteArtifact.title ?? '', projectSlug: m.websiteArtifact.projectSlug ?? '', stack: m.websiteArtifact.stack, fileCount: 0, sessionId });
    }
    if (m.documentArtifact?.status === 'ready') {
      // 构造最小 artifact 快照让条目可点（此前没有 artifact → 按钮 disabled，
      // 用户在产物列表里点了没反应）
      push('document', m.documentArtifact.artifactId ?? `doc-${i}`, m.documentArtifact.title ?? '文档',
        `${m.documentArtifact.charCount ?? 0} 字`,
        { language: 'document', artifactId: m.documentArtifact.artifactId ?? '', title: m.documentArtifact.title ?? '文档', snapshot: {}, charCount: m.documentArtifact.charCount ?? 0, sessionId });
    }
    if (m.sheetArtifact?.status === 'ready') {
      push('sheet', m.sheetArtifact.artifactId ?? `sheet-${i}`, m.sheetArtifact.title ?? '表格',
        `${m.sheetArtifact.sheetCount ?? 0} 个工作表`,
        { language: 'spreadsheet', artifactId: m.sheetArtifact.artifactId ?? '', title: m.sheetArtifact.title ?? '表格', snapshot: {}, sheetNames: m.sheetArtifact.sheetNames ?? [], sheetCount: m.sheetArtifact.sheetCount ?? 0, sessionId });
    }
    // 图片附件也算产物（用户上传或模型生成的图）
    m.attachments?.forEach((a, j) => {
      if (a.type?.startsWith('image/')) {
        push('image', `${i}-${j}-${a.name}`, a.name || '图片', a.type);
      }
    });
  });
  return out;
}

const KIND_ICON: Record<Entry['kind'], typeof Globe> = {
  ppt: Presentation,
  website: Globe,
  document: FileText,
  sheet: FileSpreadsheet,
  image: FileImage,
  file: FolderOpen,
};

export const ArtifactsPanel: React.FC<SessionPanelProps> = ({ messages, sessionId, workspaceOutputs = [] }) => {
  const [filter, setFilter] = React.useState<Kind>('all');
  const setArtifact = useChatStore((s) => s.setArtifact);
  const setSidebarOpen = useChatStore((s) => s.setSidebarOpen);
  const openTab = useChatStore((s) => s.openSidebarTab);
  const entries = React.useMemo(() => {
    const base = collect(messages, sessionId);
    // 已被结构化快照覆盖的 docx/xlsx 物理文件不再单独列一条 ——
    // build_document/build_sheet 同时产出快照与 outputs/ 文件，两套都显示
    // 会让同一份文档在产物库里出现两次（一个能编辑、一个只读预览）。
    const coveredDoc = base.some((e) => e.kind === 'document');
    const coveredSheet = base.some((e) => e.kind === 'sheet');
    const outputsForPanel = workspaceOutputs.filter((entry) => {
      const ext = (entry.name.split('.').pop() || '').toLowerCase();
      if (coveredDoc && ext === 'docx') return false;
      if (coveredSheet && ext === 'xlsx') return false;
      return true;
    });
    // 工作区文件产物：模型 write_text_file 写出的 html/csv/图片等。
    // 复用 collectOutputTabs 保证与侧栏标签的 id / url / 类型口径一致。
    const outputTabs = collectOutputTabs(outputsForPanel, sessionId);
    outputTabs.forEach((tab) => {
      const k = tab.outputKind === 'image' ? 'image' : 'file';
      const kind: Entry['kind'] = k;
      const meta = tab.outputKind === 'html' ? '网页 · 工作区' : tab.outputKind === 'image' ? '图片 · 工作区' : '数据文件 · 工作区';
      base.push({
        key: tab.id,
        kind,
        title: tab.title,
        meta,
        outputTabId: tab.id,
      });
    });
    return base;
  }, [messages, sessionId, workspaceOutputs]);
  const shown = filter === 'all' ? entries : entries.filter((e) => e.kind === filter);

  return (
    <div className="p-4">
      <div className="mb-4 flex flex-wrap gap-1.5">
        {FILTERS.map(({ id, label, Icon }) => (
          <button
            key={id}
            type="button"
            onClick={() => setFilter(id)}
            className={cn(
              'inline-flex items-center gap-1 rounded-full border px-2.5 py-1 text-[11px] font-medium transition-colors',
              filter === id
                ? 'border-[var(--ring)] bg-[var(--surface-2)] text-[var(--foreground)]'
                : 'border-[var(--border-subtle)] text-[var(--muted-foreground)] hover:text-[var(--foreground)]',
            )}
          >
            <Icon size={11} /> {label}
          </button>
        ))}
      </div>

      {entries.length === 0 ? (
        <p className="py-10 text-center text-xs text-[var(--muted-foreground)]">
          这个会话还没有产物。生成 PPT、网站或文档后，会集中出现在这里。
        </p>
      ) : shown.length === 0 ? (
        <p className="py-10 text-center text-xs text-[var(--muted-foreground)]">该分类下暂无产物</p>
      ) : (
        <ul className="flex flex-col gap-2">
          {shown.map((e) => {
            const Icon = KIND_ICON[e.kind];
            return (
              <li key={e.key}>
                <button
                  type="button"
                  title={e.artifact || e.outputTabId ? '打开预览' : '详情见消息中的工具结果'}
                  onClick={() => {
                    if (e.outputTabId) {
                      const tab = collectOutputTabs(workspaceOutputs, sessionId).find((t) => t.id === e.outputTabId);
                      if (tab) openTab(tab);
                      return;
                    }
                    if (e.artifact) {
                      // 侧栏里点产物必须**新增标签**：setArtifact 是主区域抽屉
                      // 的状态，侧栏打开时会被 Chat 的互斥逻辑立刻清掉 ——
                      // 用户看到的就是"点击没有任何反馈、无法预览/新增标签"。
                      const a = e.artifact;
                      const artifactId = ('artifactId' in a && a.artifactId) || e.key;
                      if (a.language === 'ppt') {
                        openTab({ id: `ppt:${artifactId}`, kind: 'ppt', title: e.title, artifact: a });
                      } else if (a.language === 'website') {
                        openTab({
                          id: `website:${artifactId}`,
                          kind: 'website',
                          title: e.title,
                          projectSlug: a.projectSlug,
                          stack: a.stack,
                          artifact: a,
                        });
                      } else if (a.language === 'document' || a.language === 'spreadsheet') {
                        // 关键：这里的 a.snapshot 是**空对象**（侧栏构造条目时为了
                        // 让按钮可点而塞的占位），直接拿去渲染会让编辑器内容为空、
                        // 退化成纯文本视图 —— 与刷新后自动恢复（用回源的真实快照）
                        // 表现不一致。所以先回源补快照再打开编辑器。
                        const kind = a.language === 'document' ? 'document' : 'sheet';
                        const wantedId = artifactId;
                        setSidebarOpen(false);
                        void getSessionArtifacts(sessionId)
                          .then((resp) => {
                            const docLatest = resp.document_artifact;
                            const sheetLatest = resp.sheet_artifact;
                            const full =
                              a.language === 'document'
                                ? docLatest && docLatest.artifact_id === wantedId
                                  ? { ...a, snapshot: docLatest.snapshot, title: docLatest.title ?? a.title }
                                  : a
                                : sheetLatest && sheetLatest.artifact_id === wantedId
                                  ? {
                                      ...a,
                                      snapshot: sheetLatest.snapshot,
                                      title: sheetLatest.title ?? a.title,
                                      sheetNames: sheetLatest.sheet_names ?? a.sheetNames,
                                      sheetCount: sheetLatest.sheet_count ?? a.sheetCount,
                                    }
                                  : a;
                            openTab({ id: `${kind}:${wantedId}`, kind, title: e.title, artifact: full });
                          })
                          .catch(() => {
                            // 回源失败也照样打开（至少让用户看到编辑器骨架）
                            openTab({ id: `${kind}:${wantedId}`, kind, title: e.title, artifact: a });
                          });
                      } else {
                        setArtifact(a);
                      }
                      return;
                    }
                    // 纯文本类产物（如失败日志）：打开侧栏文件 tab 定位源文件，
                    // 不再静默 disabled —— 用户点了至少能看到内容或明确提示
                    openTab({ id: `output:${e.key}`, kind: 'log', title: e.title, path: e.title });
                  }}
                  className="flex w-full items-center gap-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-2)] px-3 py-2.5 text-left transition-colors enabled:hover:border-[var(--ring)] enabled:hover:bg-[var(--surface-3)] disabled:opacity-55"
                >
                  <Icon size={16} className="shrink-0 text-[var(--muted-foreground)]" />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-xs font-semibold text-[var(--foreground)]">{e.title}</span>
                    <span className="block truncate text-[10px] text-[var(--muted-foreground)]">{e.meta}</span>
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
};
