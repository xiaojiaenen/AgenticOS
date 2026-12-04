/**
 * 首页审批档位选择器：视觉与 AgentSelector 同款（自绘 motion 下拉），
 * 行为上三档可选、非管理员无 full、选中即收起菜单。
 */
import { describe, expect, it, vi } from 'vitest';
import { createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { act } from 'react';

import { ApprovalPolicySelector } from '../ApprovalPolicySelector';

function mount(value: 'ask' | 'auto' | 'full', isAdmin: boolean, onChange: (m: string) => void) {
  const host = document.createElement('div');
  document.body.appendChild(host);
  const root = createRoot(host);
  act(() => root.render(createElement(ApprovalPolicySelector, {
    value, onChange, isAdmin, placement: 'bottom',
  })));
  return { host, root };
}

function btn(container: HTMLElement, text: string): HTMLButtonElement | undefined {
  return Array.from(container.querySelectorAll('button')).find((b) =>
    (b.textContent || '').includes(text),
  ) as HTMLButtonElement | undefined;
}

describe('ApprovalPolicySelector', () => {
  it('触发按钮显示当前档位，含下拉箭头', () => {
    const { host, root } = mount('auto', true, vi.fn());
    const trigger = btn(host, '审批: 自动放行（只读）');
    expect(trigger).toBeDefined();
    expect(trigger!.getAttribute('aria-expanded')).toBe('false');
    act(() => trigger!.click());
    expect(trigger!.getAttribute('aria-expanded')).toBe('true');
    act(() => root.unmount());
    host.remove();
  });

  it('非管理员不显示「全部放行」', () => {
    const { host, root } = mount('auto', false, vi.fn());
    const trigger = btn(host, '审批:')!;
    act(() => trigger.click());
    expect(btn(document.body, '全部放行')).toBeUndefined();
    expect(btn(document.body, '逐次确认')).toBeDefined();
    act(() => root.unmount());
    host.remove();
  });

  it('选中档位触发 onChange 并收起菜单', () => {
    const onChange = vi.fn();
    const { host, root } = mount('auto', true, onChange);
    const trigger = btn(host, '审批:')!;
    act(() => trigger.click());
    const ask = btn(document.body, '逐次确认')!;
    act(() => ask.click());
    expect(onChange).toHaveBeenCalledWith('ask');
    expect(btn(host, '审批:')!.getAttribute('aria-expanded')).toBe('false');
    act(() => root.unmount());
    host.remove();
  });
});
