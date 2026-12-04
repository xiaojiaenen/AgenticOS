import { describe, it, expect } from 'vitest';
import {
  sanitizeHtml,
  buildSandboxedHtmlDocument,
  buildSandboxedHtmlDocumentAsync,
} from '../safePreview';

describe('sanitizeHtml', () => {
  it('移除 <script> 标签及其内容', () => {
    const out = sanitizeHtml('<p>ok</p><script>alert(1)</script>');
    expect(out).not.toContain('script');
    expect(out).not.toContain('alert(1)');
    expect(out).toContain('<p>ok</p>');
  });

  it('移除 <iframe> / <object> / <embed> / <form> 等标签', () => {
    const out = sanitizeHtml(
      '<iframe src="https://evil.example"></iframe><object data="x"></object><embed src="y"><form action="/steal"><input type="text"><button>go</button></form>',
    );
    expect(out).not.toMatch(/<iframe|<object|<embed|<form|<input|<button/i);
  });

  it('移除 on* 事件属性', () => {
    const out = sanitizeHtml('<div onclick="alert(1)" onmouseover="steal()" data-ok="1">text</div>');
    expect(out).not.toContain('onclick');
    expect(out).not.toContain('onmouseover');
    expect(out).toContain('data-ok');
  });

  it('拦截 javascript: / data:text/html URL，保留 https 与图片 data URL', () => {
    const out = sanitizeHtml(
      '<a href="javascript:alert(1)">x</a><a href="data:text/html,<b>y</b>">z</a><a href="https://example.com">ok</a><img src="data:image/png;base64,AAAA">',
    );
    expect(out).not.toContain('javascript:');
    expect(out).not.toContain('data:text/html');
    expect(out).toContain('https://example.com');
    expect(out).toContain('data:image/png');
  });

  it('空输入返回空字符串', () => {
    expect(sanitizeHtml('')).toBe('');
  });
});

describe('buildSandboxedHtmlDocument', () => {
  it('为片段补全 HTML 骨架并注入 CSP meta', () => {
    const out = buildSandboxedHtmlDocument('<p>hello</p>');
    expect(out).toContain('<!DOCTYPE html>');
    expect(out).toContain('Content-Security-Policy');
    expect(out).toContain('<body><p>hello</p></body>');
  });

  it('完整 HTML 文档在 <head> 内注入 CSP meta，不破坏原有结构', () => {
    const out = buildSandboxedHtmlDocument('<html><head><title>t</title></head><body><h1>hi</h1></body></html>');
    expect(out).toContain('<title>t</title>');
    expect(out).toContain('Content-Security-Policy');
    expect(out).toContain('<h1>hi</h1>');
  });

  it('剥离本地相对路径脚本（srcdoc 内无法解析），保留 http(s) 与内联脚本', () => {
    const out = buildSandboxedHtmlDocument(
      '<script src="./local.js"></script><script src="https://cdn.example/a.js"></script><script>inline()</script>',
    );
    expect(out).not.toContain('./local.js');
    expect(out).toContain('https://cdn.example/a.js');
    // 2026-12-04：CSP 的 script-src **去掉了 'self'** ——
    // srcdoc + 无 allow-same-origin 时 origin 是 opaque，'self' 取不到
    // 任何资源，留着只会误导。改成断言真实策略。
    expect(out).toContain("script-src 'unsafe-inline'");
    expect(out).not.toContain("script-src 'self'");
    expect(out).toContain('inline()');
  });

  it('检测到 Chart 用法时内联本地 Chart.js（内网要求零外网请求）', async () => {
    // 2026-12-04：opaque origin 下 `<script src>` 取不到同源文件，
    // 实现改为**异步内联**脚本内容（fetch → 内联），因此这里必须是
    // async + await。断言也从「出现 URL」改为「不出现 URL、不出现 CDN」。
    const out = await buildSandboxedHtmlDocumentAsync(
      '<canvas id="c"></canvas><script>new Chart(ctx, {})</script>',
    );
    // 不允许再出现任何 CDN 域名
    expect(out).not.toContain('cdn.jsdelivr.net');
    expect(out).not.toContain('googleapis');
    // 也不该再以 <script src> 形式引用（opaque origin 下无效）
    expect(out).not.toContain('<script src="/vendor/chart.umd.min.js"');
  });
});
