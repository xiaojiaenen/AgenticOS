import React from 'react';
import { AnimatePresence, MotionValue } from 'motion/react';
import { Artifact } from '../../types';
import { ArtifactPanel } from './ArtifactPanel';
import { PptArtifactPanel } from '../ppt/PptArtifactPanel';
import { WebsiteArtifactPanel } from '../website/WebsiteArtifactPanel';
import { EmailArtifactPanel } from '../email/EmailArtifactPanel';

// Univer SDK gzip 后约 1.7MB。面板必须 lazy —— 其余三个面板是静态 import 的，
// 照抄那个写法会把整包拖进 Chat chunk，所有用户的首屏都变慢。
const SpreadsheetArtifactPanel = React.lazy(() =>
  import('../sheet/SpreadsheetArtifactPanel').then((module) => ({
    default: module.SpreadsheetArtifactPanel,
  })),
);

// Univer Docs 同样是 1.7MB 级别的依赖，同样必须懒加载
const DocumentArtifactPanel = React.lazy(() =>
  import('../office/DocumentArtifactPanel').then((module) => ({
    default: module.DocumentArtifactPanel,
  })),
);

/** 预加载 Univer 面板 chunk。
 *
 * 编辑器慢的根因是首次点开时才下载 1.7MB SDK + 初始化 canvas（实测约 8 秒）。
 * 会话里一旦出现文档/表格产物，就趁空闲预取代码，用户真正点开时只剩初始化，
 * 体感从「8 秒空白」降到「2~3 秒」。
 */
export function preloadArtifactPanels(kinds: Array<'document' | 'sheet'>): void {
  const run = () => {
    if (kinds.includes('document')) void import('../office/DocumentArtifactPanel');
    if (kinds.includes('sheet')) void import('../sheet/SpreadsheetArtifactPanel');
  };
  const w = window as Window & {
    requestIdleCallback?: (cb: () => void, opts?: { timeout: number }) => number;
  };
  if (typeof w.requestIdleCallback === 'function') {
    w.requestIdleCallback(run, { timeout: 3000 });
  } else {
    setTimeout(run, 1200);
  }
}

interface ChatArtifactAreaProps {
  artifact: Artifact | null;
  onClose: () => void;
  borderColor: MotionValue<string>;
  onPptThemeChange?: (newHtml: string, theme: string) => void;
  /** 切换历史版本时替换当前产物 */
  onSwitchArtifact?: (artifact: Artifact) => void;
  onEmailConfirm?: (approvalId: string) => void;
  onEmailCancel?: (approvalId: string) => void;
  sessionId?: string | null;
}

export const ChatArtifactArea = React.memo(({
  artifact,
  onClose,
  borderColor,
  onPptThemeChange,
  onEmailConfirm,
  onEmailCancel,
  sessionId,
  onSwitchArtifact,
}: ChatArtifactAreaProps) => (
  <AnimatePresence mode="wait">
    {artifact?.language === 'ppt' ? (

      <PptArtifactPanel
        key="ppt"
        artifact={artifact}
        onClose={onClose}
        borderColor={borderColor}
        onThemeChange={onPptThemeChange}
        onSwitchVersion={onSwitchArtifact}
      />
    ) : artifact?.language === 'website' ? (
      <WebsiteArtifactPanel
        key="website"
        artifact={artifact}
        onClose={onClose}
        borderColor={borderColor}
        sessionId={sessionId ?? undefined}
        onSwitchVersion={onSwitchArtifact}
      />
    ) : artifact?.language === 'spreadsheet' ? (
      <React.Suspense
        key="spreadsheet"
        fallback={
          <div className="flex h-full items-center justify-center text-sm text-[var(--muted-foreground)]">
            正在加载表格…
          </div>
        }
      >
        <SpreadsheetArtifactPanel
          artifact={artifact}
          onClose={onClose}
          borderColor={borderColor}
          sessionId={sessionId ?? undefined}
          onSwitchVersion={onSwitchArtifact}
        />
      </React.Suspense>
    ) : artifact?.language === 'document' ? (
      <React.Suspense
        key="document"
        fallback={
          <div className="flex h-full items-center justify-center text-sm text-[var(--muted-foreground)]">
            正在加载文档…
          </div>
        }
      >
        <DocumentArtifactPanel
          artifact={artifact}
          onClose={onClose}
          borderColor={borderColor}
          sessionId={sessionId ?? undefined}
          onSwitchVersion={onSwitchArtifact}
        />
      </React.Suspense>
    ) : artifact?.language === 'email' ? (
      <EmailArtifactPanel
        key="email"
        artifact={artifact}
        onClose={onClose}
        onConfirm={onEmailConfirm || (() => {})}
        onCancel={onEmailCancel || (() => {})}
      />
    ) : artifact ? (
      <ArtifactPanel
        key="code"
        artifact={artifact}
        onClose={onClose}
        borderColor={borderColor}
      />
    ) : null}
  </AnimatePresence>
));
