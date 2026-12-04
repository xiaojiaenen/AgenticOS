import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest';
import { createRoot, type Root } from 'react-dom/client';
import { act } from 'react';
import { ActivityHub } from '../ActivityHub';
import {
  useActivityNoticeStore,
  useFileUploadStore,
  usePptExportStore,
  useRunControlStore,
  useSiteDeployStore,
} from '@/stores/activityStores';
import { useChatStore } from '@/stores/chatStore';

describe('ActivityHub 与全局任务状态 stores', () => {
  let container: HTMLElement;
  let root: Root;

  beforeEach(() => {
    useFileUploadStore.getState().finish();
    usePptExportStore.getState().finish();
    useSiteDeployStore.getState().finish();
    useRunControlStore.getState().clear();
    useActivityNoticeStore.getState().clear();
    useChatStore.setState((s) => ({
      ...s,
      runStatus: { phase: 'idle', label: '', step: 0, maxSteps: 0 },
    }));
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => {
      root.unmount();
    });
    container.remove();
  });

  it('空闲状态下零渲染，不占用视口或 DOM', () => {
    act(() => {
      root.render(<ActivityHub />);
    });
    expect(container.firstChild).toBeNull();
  });

  it('多任务并发时聚合显示计数并支持展开详情与取消上传', () => {
    const abortMock = vi.fn();
    act(() => {
      useFileUploadStore.getState().begin([{ name: 'report.pdf', total: 2048 }], abortMock);
      useFileUploadStore.getState().setProgress(0, 0.5);
      usePptExportStore.getState().begin('季度汇报');
      useSiteDeployStore.getState().begin('site-alpha', 'deploying');
      useSiteDeployStore.getState().begin('site-beta', 'deployed', 'https://example.com/beta');
      useActivityNoticeStore.getState().push({ kind: 'context_compressed', title: '上下文已压缩' }, 0);
    });

    act(() => {
      root.render(<ActivityHub />);
    });

    const toggleBtn = container.querySelector('button[aria-expanded]') as HTMLButtonElement;
    expect(toggleBtn).toBeTruthy();
    expect(toggleBtn.textContent).toContain('上传 50%');
    expect(toggleBtn.textContent).toContain('5');

    act(() => {
      toggleBtn.click();
    });

    expect(container.textContent).toContain('实时任务与通知');
    expect(container.textContent).toContain('正在上传 1 个文件');
    expect(container.textContent).toContain('季度汇报');
    expect(container.textContent).toContain('site-alpha');
    expect(container.textContent).toContain('site-beta');
    expect(container.textContent).toContain('上下文已压缩');

    const cancelUploadBtn = Array.from(container.querySelectorAll('button')).find((b) =>
      b.textContent?.includes('取消'),
    );
    expect(cancelUploadBtn).toBeTruthy();
    act(() => {
      cancelUploadBtn!.click();
    });

    expect(abortMock).toHaveBeenCalledTimes(1);
    expect(useFileUploadStore.getState().files).toBeNull();
  });

  it('useSiteDeployStore 按 slug 独立维护状态，互不覆盖', () => {
    act(() => {
      useSiteDeployStore.getState().begin('slug-1', 'pending');
      useSiteDeployStore.getState().begin('slug-2', 'deploying');
      useSiteDeployStore.getState().setStatus('slug-1', 'deployed', 'https://sites.local/1');
    });

    const jobs = useSiteDeployStore.getState().jobs;
    expect(jobs['slug-1']?.status).toBe('deployed');
    expect(jobs['slug-1']?.deployUrl).toBe('https://sites.local/1');
    expect(jobs['slug-2']?.status).toBe('deploying');

    act(() => {
      useSiteDeployStore.getState().dismiss('slug-1');
    });
    expect(useSiteDeployStore.getState().jobs['slug-1']).toBeUndefined();
    expect(useSiteDeployStore.getState().jobs['slug-2']?.status).toBe('deploying');
  });
});
