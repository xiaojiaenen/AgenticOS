/**
 * 回归：侧栏「会话产物」里点击任意产物必须新增标签（能预览）。
 *
 * 线上故障：点击条目走的是 setArtifact（主区域抽屉状态），而侧栏打开时
 * Chat 会把 artifact 立刻清掉 —— 用户看到"点击没有任何反馈，也无法预览和
 * 新增标签"。修复：按产物类型构造 SidebarTab 并 openTab。
 */
import { describe, expect, it, beforeEach, afterEach } from 'vitest';
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { ArtifactsPanel } from '../ArtifactsPanel';
import { useChatStore } from '../../../stores/chatStore';
import type { Message } from '../../../types';

const websiteMsg: Message = {
  id: 'm1', role: 'model', text: '',
  websiteArtifact: { status: 'ready', artifactId: 'web1', title: '我的站点', projectSlug: 'u1_x', stack: 'vue' },
};

const pptMsg: Message = {
  id: 'm2', role: 'model', text: '',
  pptArtifact: { status: 'ready', artifactId: 'ppt1', title: '演示', html: '<svg/>', slideCount: 2 },
};

describe('ArtifactsPanel click opens sidebar tabs', () => {
  let container: HTMLDivElement;
  let root: ReturnType<typeof createRoot>;

  beforeEach(() => {
    useChatStore.setState({ sidebarTabs: [], activeSidebarTabId: null, sidebarOpen: false, artifact: null });
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
  });

  const renderPanel = (messages: Message[]) => {
    act(() => root.render(
      <ArtifactsPanel messages={messages} sessionId="s1" workspaceOutputs={[]} onClose={() => undefined} />,
    ));
  };

  const clickByText = (text: string) => {
    const btn = Array.from(container.querySelectorAll('button')).find((b) =>
      (b.textContent || '').includes(text),
    );
    if (!btn) throw new Error(`未找到产物条目: ${text}`);
    act(() => (btn as HTMLButtonElement).click());
  };

  it('网站产物：点击新增 website 标签并打开侧栏', () => {
    renderPanel([websiteMsg]);
    clickByText('我的站点');
    const state = useChatStore.getState();
    expect(state.sidebarOpen).toBe(true);
    expect(state.sidebarTabs.some((t) => t.kind === 'website' && t.id === 'website:web1')).toBe(true);
    expect(state.artifact).toBeNull();
  });

  it('PPT 产物：点击新增 ppt 标签', () => {
    renderPanel([pptMsg]);
    clickByText('演示');
    const state = useChatStore.getState();
    expect(state.sidebarTabs.some((t) => t.kind === 'ppt' && t.id === 'ppt:ppt1')).toBe(true);
  });
});
