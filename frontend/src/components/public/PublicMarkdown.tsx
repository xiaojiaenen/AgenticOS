/**
 * 公开聊天页的 Markdown 渲染器。
 *
 * 与主聊天页（ChatMessage.tsx）共用同一套 CodeBlock（含语言标签 + 复制按钮）
 * 和 MarkdownTable 组件，但去掉依赖登录态与会话工作区的部分：
 * - OutputImage 的 src 重写需要带鉴权端点（访客没有 token）；
 * - 搜索高亮 / 产物打开 / LaTex 配置读取都依赖主站 store。
 *
 * 目标是让访客看到和登录后一致的排版（表格/代码块/列表/标题），
 * 同时不把主站的状态管理拖进公开页。
 */
import React from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { CodeBlock, MarkdownTable, MarkdownTableHead, MarkdownTableRow } from '../chat/ChatMessageSubComponents';

interface PublicMarkdownProps {
  text: string;
}

// 表格单元格沿用与主站一致的 token 化样式（公开页没有搜索高亮）
const TH = ({ children }: { children: React.ReactNode }) => (
  <th className="whitespace-nowrap border-b border-[var(--border-medium)] bg-[var(--surface-2)] px-3 py-2 text-left text-xs font-semibold text-[var(--foreground)]">
    {children}
  </th>
);
const TD = ({ children }: { children: React.ReactNode }) => (
  <td className="border-b border-[var(--border-subtle)] px-3 py-2 align-top text-xs text-[var(--foreground)]">
    {children}
  </td>
);

export const PublicMarkdown: React.FC<PublicMarkdownProps> = React.memo(({ text }) => (
  <div className="prose break-words [overflow-wrap:anywhere] prose-p:my-0 prose-pre:my-2 prose-pre:bg-transparent prose-pre:p-0 prose-pre:shadow-none prose-pre:border-none">
    <ReactMarkdown
      remarkPlugins={[remarkGfm]}
      components={{
        // CodeBlock 自身带复制按钮与语言标签；公开页不传 onOpenArtifact
        code: (props) => <CodeBlock {...props} />,
        pre: ({ children }) => <>{children}</>,
        table: ({ children }) => <MarkdownTable>{children}</MarkdownTable>,
        thead: ({ children }) => <MarkdownTableHead>{children}</MarkdownTableHead>,
        tr: ({ children }) => <MarkdownTableRow>{children}</MarkdownTableRow>,
        th: ({ children }) => <TH>{children}</TH>,
        td: ({ children }) => <TD>{children}</TD>,
        // 外部链接新窗口打开 + noopener（访客内容里的链接不可信）
        a: ({ href, children }) => (
          <a href={href} target="_blank" rel="noopener noreferrer nofollow">
            {children}
          </a>
        ),
      }}
    >
      {text}
    </ReactMarkdown>
  </div>
));

PublicMarkdown.displayName = 'PublicMarkdown';
