import { describe, it, expect } from 'vitest';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { resolve, join } from 'node:path';

/**
 * 回归：`<img>` 必须有 alt（§5.5）。
 *
 * 背景：ChatGPT 插件 UI 规范要求"所有图片必须有 alt"。
 * 当前代码里所有 `<img>` 都已有 alt，但没有任何门禁防止未来回归。
 *
 * 修法：eslint 自定义规则 `local/require-img-alt`（零依赖，不引入
 * eslint-plugin-jsx-a11y 整包）。装饰图必须写 `alt=""` 而不是省略 ——
 * 省略会让读屏念出文件名。
 *
 * 本测试从两个角度锁住：① eslint 配置里确实声明了规则
 * ② 源码里当前没有漏 alt 的 `<img>`
 */

const SRC = resolve(__dirname, '../..');

function walkTsx(dir: string, out: string[] = []): string[] {
  for (const entry of readdirSync(dir)) {
    const p = join(dir, entry);
    const st = statSync(p);
    if (st.isDirectory()) {
      if (entry === 'node_modules' || entry === 'dist') continue;
      walkTsx(p, out);
    } else if (entry.endsWith('.tsx')) {
      out.push(p);
    }
  }
  return out;
}

/** 找没有 alt 的 <img>（跳过注释行与展开属性）。 */
function findImgWithoutAlt(): string[] {
  const hits: string[] = [];
  for (const file of walkTsx(SRC)) {
    const txt = readFileSync(file, 'utf8');
    const re = /<img\b/g;
    let m: RegExpExecArray | null;
    while ((m = re.exec(txt)) !== null) {
      const end = txt.indexOf('>', m.index);
      if (end === -1) continue;
      const tag = txt.slice(m.index, end + 1);
      const lineStart = txt.lastIndexOf('\n', m.index) + 1;
      const prefix = txt.slice(lineStart, m.index).trimStart();
      // 注释里的 <img> 不算
      if (prefix.startsWith('//') || prefix.startsWith('*') || prefix.startsWith('/*')) continue;
      if (/\balt\s*=/.test(tag)) continue;
      // 展开属性无法静态判断，放行（与 eslint 规则同口径）
      if (/\{\.\.\./.test(tag)) continue;
      const line = txt.slice(0, m.index).split('\n').length;
      hits.push(`${file.replace(SRC, 'src')}:${line}`);
    }
  }
  return hits;
}

describe('eslint 配置声明了 alt 规则', () => {
  const cfg = readFileSync(resolve(SRC, '../eslint.config.js'), 'utf8');

  it('有 require-img-alt 规则定义', () => {
    expect(cfg).toContain('require-img-alt');
  });

  it('规则以 error 级别启用', () => {
    expect(cfg).toMatch(/['"]local\/require-img-alt['"]\s*:\s*['"]error['"]/);
  });

  it('检查 JSXOpeningElement', () => {
    expect(cfg).toContain('JSXOpeningElement');
  });

  it('放行展开属性（避免误报）', () => {
    expect(cfg).toContain('JSXSpreadAttribute');
  });
});

describe('源码里没有漏 alt 的 <img>', () => {
  it('全部 <img> 都带 alt', () => {
    const hits = findImgWithoutAlt();
    expect(hits, `以下 <img> 缺 alt：\n${hits.join('\n')}`).toEqual([]);
  });
});
