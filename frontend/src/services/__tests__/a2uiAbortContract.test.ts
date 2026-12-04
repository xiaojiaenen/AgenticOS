import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

/**
 * 回归：A2UI 提交触发的 abort 必须登记为「用户主动停止」（P1-27）。
 *
 * 背景：A2UI 界面在**本轮流式过程中**下发。用户填完点提交时 isLoading
 * 仍为 true，代码会 abort 当前流、把动作排队。但那次 abort **没有**登记到
 * `userStoppedSessionsRef` —— 收尾逻辑把它当成「连接意外中断」，
 * 用户每提交一次表单就被弹一次错误提示。
 *
 * 修法：abort 前 `userStoppedSessionsRef.current.add(a2uiKey)`，
 * 与「停止」按钮走同一套登记语义。
 *
 * 这类生命周期语义难以在 jsdom 里模拟真实 abort → 收尾，源码级约束足够防回归。
 */
const SRC = readFileSync(
  resolve(__dirname, '../../hooks/useChatStream.ts'),
  'utf8',
);

describe('A2UI 提交的 abort 语义', () => {
  it('A2UI 分支在 abort 前登记 userStopped', () => {
    const idx = SRC.indexOf("if (source === 'a2ui' && streaming)");
    expect(idx).toBeGreaterThan(-1);
    // 取到下一个 return true 为止（该分支结束）
    const end = SRC.indexOf('return true;', idx);
    const block = SRC.slice(idx, end);

    const addPos = block.indexOf('userStoppedSessionsRef.current.add(');
    const abortPos = block.indexOf('.abort()');
    expect(addPos, 'A2UI 分支缺少 userStopped 登记').toBeGreaterThan(-1);
    expect(abortPos, 'A2UI 分支缺少 abort 调用').toBeGreaterThan(-1);
    expect(addPos, '登记必须在 abort 之前').toBeLessThan(abortPos);
  });

  it('「停止」按钮同样登记（语义一致）', () => {
    const idx = SRC.indexOf('const handleStopGeneration');
    expect(idx).toBeGreaterThan(-1);
    const block = SRC.slice(idx, idx + 2500);
    expect(block).toContain('userStoppedSessionsRef.current.add(');
  });

  it('收尾逻辑消费该集合（不会误报）', () => {
    expect(SRC).toContain('userStoppedSessionsRef.current.delete(');
    expect(SRC).toMatch(/userStopped/);
  });
});
