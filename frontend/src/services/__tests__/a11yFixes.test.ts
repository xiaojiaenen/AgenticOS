import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

/**
 * 回归：可访问性修复（§5.5）。
 *
 * 1. `<th role="button">` 会覆盖隐式的 columnheader，读屏拿不到表头与
 *    单元格的关联；`aria-sort` 挂在 role=button 上也是 axe 的
 *    aria-allowed-attr 违规。这是全站唯一的表格抽象，所有面板都继承。
 * 2. `<MotionConfig reducedMotion="user">` 必须包住路由 ——
 *    大片位移动效是前庭敏感的主要触发源。
 * 3. 乱码注释（编码损坏）必须清掉。
 * 4. 手写分页要换统一 `<Pagination>` 组件。
 */

const read = (p: string) => readFileSync(resolve(__dirname, p), 'utf8');

describe('data-table 表头语义', () => {
  const src = read('../../components/admin/data-table.tsx');

  it('th 不能有 role="button"', () => {
    // 去掉注释行再检查
    const code = src
      .split('\n')
      .filter((l) => !l.trim().startsWith('//') && !l.trim().startsWith('*'))
      .join('\n');
    expect(code).not.toMatch(/role=\{canSort \? 'button'/);
    expect(code).not.toMatch(/role="button"/);
  });

  it('th 保持 aria-sort（原生 columnheader 才允许）', () => {
    expect(src).toContain('aria-sort=');
  });

  it('可排序表头用内部真实 button', () => {
    const code = src
      .split('\n')
      .filter((l) => !l.trim().startsWith('//') && !l.trim().startsWith('*'))
      .join('\n');
    expect(code).toContain('<button');
    expect(code).toContain('type="button"');
  });

  it('可排序表头有 focus-visible ring（键盘可见焦点）', () => {
    expect(src).toContain('focus-visible:ring');
  });
});

describe('reduced-motion 全局配置', () => {
  it('App.tsx 有 MotionConfig reducedMotion="user"', () => {
    const src = read('../../App.tsx');
    expect(src).toContain('MotionConfig');
    expect(src).toContain('reducedMotion="user"');
  });

  it('MotionConfig 包住路由内容', () => {
    const src = read('../../App.tsx');
    const open = src.indexOf('<MotionConfig');
    const close = src.indexOf('</MotionConfig>');
    const router = src.indexOf('<Router>');
    expect(open).toBeGreaterThan(-1);
    expect(close).toBeGreaterThan(open);
    expect(open).toBeGreaterThan(router);
  });
});

describe('乱码注释清理', () => {
  it('ChatMessage.tsx 无编码损坏的注释', () => {
    const src = read('../../components/chat/ChatMessage.tsx');
    // 连续 4 个以上问号 = 编码损坏的典型特征
    const bad = src
      .split('\n')
      .filter((l) => /\/\/.*\?{4,}|\/\*.*\?{4,}/.test(l));
    expect(bad).toEqual([]);
  });
});

describe('分页统一', () => {
  it('AuditLogTab 使用统一 Pagination 组件', () => {
    const src = read('../../components/admin/AuditLogTab.tsx');
    expect(src).toContain("from '@/components/admin/Pagination'");
    expect(src).toContain('<Pagination');
  });

  it('AuditLogTab 不再手写上一页/下一页', () => {
    const src = read('../../components/admin/AuditLogTab.tsx');
    const code = src
      .split('\n')
      .filter((l) => !l.trim().startsWith('//'))
      .join('\n');
    expect(code).not.toContain('上一页');
    expect(code).not.toContain('下一页');
  });
});
