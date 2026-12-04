import { describe, it, expect } from 'vitest';
import { normalizeDecision } from '../../components/chat/DecisionPanel';

/**
 * 回归：PPT 计划的结构化下发与渲染（§8.15）。
 *
 * 背景：`submit_slide_plan` 用 `ask_user_decision` 阻塞等待确认，计划内容
 * 只以**纯文本**塞进 `context`，前端用 `<pre>` 渲染 —— 一份 12 页的计划
 * 变成 30 多行等宽文字，用户很难在确认前扫读"第几页是什么布局、讲什么"。
 *
 * 修法：后端在 `user_decision` 事件里额外下发结构化 `plan` 数组 +
 * `kind="ppt_slide_plan"`；前端据此渲染**计划卡片**（页码 + 布局标签 +
 * 标题 + 可折叠内容）。拿不到 `plan` 时回退纯文本，向后兼容。
 */

const makeRaw = (overrides: Record<string, unknown> = {}) => ({
  decision_id: 'd1',
  question: '已规划 3 页幻灯片，确认开始生成？',
  options: ['确认开始生成', '修改方案'],
  context: '第1页 [cover] 封面\n内容: AI 科普',
  allow_custom: false,
  ...overrides,
});

describe('normalizeDecision 解析 plan', () => {
  it('解析结构化计划', () => {
    const d = normalizeDecision(
      makeRaw({
        plan: [
          { slide_num: 1, layout: 'cover', title: '封面', content: 'AI 科普' },
          { slide_num: 2, layout: 'toc', title: '目录', content: '' },
        ],
        kind: 'ppt_slide_plan',
      }),
    );
    expect(d).not.toBeNull();
    expect(d!.plan).toHaveLength(2);
    expect(d!.plan![0]).toEqual({
      slide_num: 1,
      layout: 'cover',
      title: '封面',
      content: 'AI 科普',
    });
    expect(d!.kind).toBe('ppt_slide_plan');
  });

  it('无 plan 时为 undefined（向后兼容旧后端）', () => {
    const d = normalizeDecision(makeRaw());
    expect(d!.plan).toBeUndefined();
    expect(d!.context).toBeTruthy();
  });

  it('plan 非数组时丢弃', () => {
    expect(normalizeDecision(makeRaw({ plan: 'not-an-array' }))!.plan).toBeUndefined();
    expect(normalizeDecision(makeRaw({ plan: {} }))!.plan).toBeUndefined();
  });

  it('plan 为空数组时丢弃（无意义）', () => {
    expect(normalizeDecision(makeRaw({ plan: [] }))!.plan).toBeUndefined();
  });

  it('脏条目被归一而非丢弃整份计划', () => {
    const d = normalizeDecision(
      makeRaw({
        plan: [
          { slide_num: 'x', layout: 123, title: null, content: undefined },
          { slide_num: 2, layout: 'toc', title: '目录', content: 'c' },
        ],
      }),
    );
    expect(d!.plan).toHaveLength(2);
    expect(d!.plan![0]).toEqual({
      slide_num: null,
      layout: '',
      title: '',
      content: '',
    });
    expect(d!.plan![1].slide_num).toBe(2);
  });

  it('NaN / Infinity 的 slide_num 归一为 null', () => {
    const d = normalizeDecision(
      makeRaw({ plan: [{ slide_num: NaN, layout: 'a', title: 't', content: '' }] }),
    );
    expect(d!.plan![0].slide_num).toBeNull();
  });

  it('kind 非字符串时丢弃', () => {
    expect(normalizeDecision(makeRaw({ kind: 42 }))!.kind).toBeUndefined();
  });
});

describe('原有字段不受影响', () => {
  it('question / options / context / allow_custom 保持', () => {
    const d = normalizeDecision(makeRaw());
    expect(d!.question).toContain('确认开始生成');
    expect(d!.options).toEqual(['确认开始生成', '修改方案']);
    expect(d!.context).toContain('第1页');
    expect(d!.allow_custom).toBe(false);
  });

  it('options 为 JSON 字符串时仍能解析', () => {
    const d = normalizeDecision(makeRaw({ options: '["A","B"]' }));
    expect(d!.options).toEqual(['A', 'B']);
  });
});

describe('源码级：卡片渲染存在且保留回退', () => {
  it('DecisionPanel 有 SlidePlanCard 组件', async () => {
    const { readFileSync } = await import('node:fs');
    const { resolve } = await import('node:path');
    const src = readFileSync(
      resolve(__dirname, '../../components/chat/DecisionPanel.tsx'),
      'utf8',
    );
    expect(src).toContain('SlidePlanCard');
    // 回退路径必须还在（旧后端兼容）
    expect(src).toContain('decision.plan && decision.plan.length > 0');
    expect(src).toContain('<pre');
  });
});

describe('后端源码：plan 字段已下发', () => {
  it('ppt_tools 构造结构化 plan', async () => {
    const { readFileSync } = await import('node:fs');
    const { resolve } = await import('node:path');
    const src = readFileSync(
      resolve(__dirname, '../../../../backend/app/tools/ppt_tools.py'),
      'utf8',
    );
    expect(src).toContain('structured_plan');
    expect(src).toContain('"plan": structured_plan');
    expect(src).toContain('"kind": "ppt_slide_plan"');
    // context 仍保留（旧消费方依赖）
    expect(src).toContain('"context": summary');
  });
});

