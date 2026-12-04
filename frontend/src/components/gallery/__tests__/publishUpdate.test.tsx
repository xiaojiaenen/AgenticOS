/**
 * 已发布作品再次提交 = 更新发布。
 *
 * 回归：旧实现把 deployed 当终态，按钮直接禁用「已发布」，用户改了产物
 * 也无法更新线上版本。现在 deployed 显示「更新发布」并允许再次提交；
 * pending_update（更新审批中）则禁止重复提交并给出明确提示。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { act } from 'react';

const apiFetchMock = vi.fn();
vi.mock('../../../services/apiClient', () => ({
  apiFetch: (...args: unknown[]) => apiFetchMock(...args),
  ApiError: Error,
}));

import { PublishToGalleryButton } from '../PublishToGalleryButton';

function findButtonByText(container: HTMLElement, text: string): HTMLButtonElement | undefined {
  return Array.from(container.querySelectorAll('button')).find((b) =>
    (b.textContent || '').includes(text),
  ) as HTMLButtonElement | undefined;
}

describe('PublishToGalleryButton 更新发布状态', () => {
  let host: HTMLDivElement;
  let root: ReturnType<typeof createRoot>;

  beforeEach(() => {
    apiFetchMock.mockReset();
    host = document.createElement('div');
    document.body.appendChild(host);
    root = createRoot(host);
  });

  const openDialog = async (status: string) => {
    apiFetchMock.mockResolvedValue({
      items: [{ status, id: 1, kind: 'ppt', source_ref: 'art-1' }],
    });
    await act(async () => {
      root.render(createElement(PublishToGalleryButton, {
        kind: 'ppt', sessionId: 's1', sourceRef: 'art-1', title: '季度复盘',
      }));
    });
    const trigger = findButtonByText(host, '公开');
    expect(trigger).toBeDefined();
    await act(async () => {
      trigger!.click();
      // 弹窗 portal 到 body；等 refresh() 的 promise 落地
      await new Promise((r) => setTimeout(r, 20));
    });
  };

  it('已发布时按钮显示「更新发布」且可点击', async () => {
    await openDialog('deployed');

    // 弹窗 portal 到 document.body
    const submit = findButtonByText(document.body, '更新发布');
    expect(submit).toBeDefined();
    expect(submit!.disabled).toBe(false);
  });

  it('更新审批中时按钮禁用并显示「审批中」', async () => {
    await openDialog('pending_update');

    expect(document.body.textContent).toContain('更新申请已提交');
    const submit = findButtonByText(document.body, '审批中');
    expect(submit).toBeDefined();
    expect(submit!.disabled).toBe(true);
  });
});
