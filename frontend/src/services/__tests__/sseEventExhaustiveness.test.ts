import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

/**
 * 回归：SSE 事件分发的穷尽性门禁（§8.16）。
 *
 * 背景：`applyAgentEvent` 是一条 `if` 链分发 17 种事件，没有穷尽性检查。
 * 后端**新增一个事件**时前端会静默忽略 —— 用户看到的是"某些东西不出现"，
 * 没有任何报错。
 *
 * 修法两层：
 * 1. **编译期**：`AgentEventName` 联合类型 + 末尾 `Exclude<AgentEventName, Handled>`
 *    断言为 `never`。往联合类型加名字而没加进 `Handled` → tsc 报错。
 * 2. **运行时**：`KNOWN_EVENTS` 之外的未知事件名走 `console.warn('未知事件', name)`
 *    —— 后端部署了新版本而前端还没更新时，排障有线索。
 */

const SRC = readFileSync(
  resolve(__dirname, '../../services/agent/events.ts'),
  'utf8',
);

describe('AgentEventName 联合类型', () => {
  it('声明了全部 17 个事件', () => {
    const expected = [
      'session', 'run_status', 'delta', 'reasoning_delta', 'chart', 'a2ui',
      'tool_calls', 'tool_results', 'tool_error', 'approval_required',
      'api_approval_required', 'user_input_required', 'user_decision',
      'artifact_ready', 'done', 'error', 'keepalive',
    ];
    const unionBlock = SRC.slice(
      SRC.indexOf('export type AgentEventName'),
      SRC.indexOf('const KNOWN_EVENTS'),
    );
    for (const name of expected) {
      expect(unionBlock, `联合类型缺少 ${name}`).toContain(`'${name}'`);
    }
    expect(expected).toHaveLength(17);
  });

  it('参数类型允许未知事件名进来（运行时兜底）', () => {
    expect(SRC).toMatch(/event:\s*AgentEventName\s*\|\s*\(string & \{\}\)/);
  });
});

describe('编译期穷尽性检查', () => {
  it('有 never 断言', () => {
    expect(SRC).toContain('const _exhaustive: never');
  });

  it('Handled 类型覆盖全部已处理事件', () => {
    const idx = SRC.indexOf('type Handled =');
    expect(idx).toBeGreaterThan(-1);
    const block = SRC.slice(idx, idx + 600);
    // 只统计 `| 'name'` 形式的成员（避免把注释里的名字算进来）
    const names = Array.from(block.matchAll(/\|\s*'([a-z0-9_]+)'/g)).map(
      (m) => m[1],
    );
    expect(new Set(names).size, `Handled 只列了 ${new Set(names).size} 个：${names}`).toBe(17);
  });

  it('断言用 Exclude 而不是裸 never', () => {
    // 裸 `never = event` 会因为 `(string & {})` 直接失败，必须 Exclude
    expect(SRC).toContain('Exclude<AgentEventName, Handled>');
  });
});

describe('运行时未知事件兜底', () => {
  it('未知事件走 console.warn 而不是静默忽略', () => {
    expect(SRC).toContain("console.warn('未知事件', event)");
  });

  it('未知事件不抛错（不该让整条流失败）', () => {
    const idx = SRC.indexOf("console.warn('未知事件'");
    const block = SRC.slice(Math.max(0, idx - 400), idx + 200);
    expect(block).not.toContain('throw');
  });
});

describe('制品缓存失效（§5.3）', () => {
  it('artifact_ready 分支调用 invalidateSessionArtifacts', () => {
    const idx = SRC.indexOf("if (event === 'artifact_ready')");
    expect(idx).toBeGreaterThan(-1);
    const block = SRC.slice(idx, idx + 500);
    expect(block).toContain('invalidateSessionArtifacts(');
  });
});
