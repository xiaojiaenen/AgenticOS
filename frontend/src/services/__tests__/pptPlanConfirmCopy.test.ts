import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

/**
 * 回归：PPT 计划确认的文案必须与后端实际行为一致（§8.15）。
 *
 * 背景：前端 `SlideLivePreview` 曾写「未确认将按默认同意继续」，但后端
 * 实测**不会**默认同意：
 * - `decision_tools.request_decision` 超时抛 `InteractionTimeout`
 * - `ppt_tools.submit_slide_plan` 拿到 `answer is None` 后返回
 *   「用户未在规定时间内确认…请等待用户回复」
 *
 * 前后端文案矛盾会让用户误以为"不点也会继续"，从而错过确认窗口。
 * 高价值操作（生成整套幻灯片）默认同意本身也是危险默认值。
 */

const FRONTEND = readFileSync(
  resolve(__dirname, '../../components/ppt/SlideLivePreview.tsx'),
  'utf8',
);

const BACKEND_PPT = readFileSync(
  resolve(__dirname, '../../../../backend/app/tools/ppt_tools.py'),
  'utf8',
);

const BACKEND_DECISION = readFileSync(
  resolve(__dirname, '../../../../backend/app/tools/decision_tools.py'),
  'utf8',
);

describe('后端行为：超时不默认同意', () => {
  it('decision_tools 超时抛 InteractionTimeout', () => {
    expect(BACKEND_DECISION).toContain('InteractionTimeout');
  });

  it('ppt_tools 在 answer is None 时返回等待提示', () => {
    const idx = BACKEND_PPT.indexOf('if answer is None:');
    expect(idx).toBeGreaterThan(-1);
    const block = BACKEND_PPT.slice(idx, idx + 300);
    expect(block).toContain('未在规定时间内确认');
    // 不能有"默认同意/继续生成"的语义
    expect(block).not.toContain('默认同意');
  });
});

describe('前端文案与后端一致', () => {
  it('不再声称「未确认将按默认同意继续」', () => {
    // 允许出现在解释性注释里，但不能出现在用户可见文案中
    const lines = FRONTEND.split('\n');
    const visible = lines.filter(
      (l) => !l.trim().startsWith('//') && !l.trim().startsWith('*') && !l.trim().startsWith('{/*'),
    );
    const joined = visible.join('\n');
    expect(joined).not.toContain('按默认同意继续');
  });

  it('明确说明未确认时不会开始', () => {
    expect(FRONTEND).toContain('未确认时生成不会开始');
  });

  it('仍有引导用户去确认卡片', () => {
    expect(FRONTEND).toContain('确认开始生成');
  });
});

describe('确认交互仍在（未被误删）', () => {
  it('ppt_tools 仍调用 request_decision', () => {
    expect(BACKEND_PPT).toContain('request_decision');
  });

  it('决策事件带两个选项', () => {
    const idx = BACKEND_PPT.indexOf('"options"');
    expect(idx).toBeGreaterThan(-1);
    const block = BACKEND_PPT.slice(idx, idx + 120);
    expect(block).toContain('确认开始生成');
    expect(block).toContain('修改方案');
  });
});
