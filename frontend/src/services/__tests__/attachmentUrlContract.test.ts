import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

/**
 * 回归：消息附件必须用**服务端 URL**，不能用 `blob:` URL（2026-12-04）。
 *
 * 症状：附件预览此前用 `URL.createObjectURL(file)` 生成 `blob:` URL，
 * 只在组件卸载时统一 revoke。用户切走页面再回来、或刷新后从 localStorage
 * 恢复消息时，blob 已失效而消息里还留着它 → 图片裂开。
 *
 * 修法：附件走 `/api/v1/agent/sessions/{sid}/uploads/{filename}`，
 * 由后端按会话归属鉴权读盘，刷新/重挂载都能正常显示。
 *
 * 本测试直接读源码断言 —— 这类"生命周期语义"很难在 jsdom 里模拟真实
 * 卸载/重挂载，而源码级约束足够防回归。
 */
const SRC = readFileSync(
  resolve(__dirname, '../../hooks/useChatStream.ts'),
  'utf8',
);

describe('消息附件 URL 契约', () => {
  it('不得再用 createObjectURL 生成附件预览 URL', () => {
    expect(SRC).not.toMatch(/URL\.createObjectURL\(/);
  });

  it('附件 URL 指向服务端 uploads 端点', () => {
    expect(SRC).toMatch(/\/api\/v1\/agent\/sessions\/.*\/uploads\//);
  });

  it('附件在上传完成后回填（不是发送前就用本地文件构造）', () => {
    // buildAttachments 的入参是「已上传结果」，不是 File[]
    expect(SRC).toMatch(
      /function buildAttachments\(\s*uploaded:\s*\{\s*filename:\s*string/,
    );
    expect(SRC).toMatch(/uploadedFiles\.length > 0/);
  });

  it('非图片附件不生成预览 URL（避免无意义请求）', () => {
    expect(SRC).toMatch(/mime\.startsWith\('image\/'\)/);
  });
});
