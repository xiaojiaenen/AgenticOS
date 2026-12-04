import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

/**
 * 回归：请求层必须 transport 无关地共用鉴权/401/错误归一化（§5.4）。
 *
 * 背景：`apiFetch`（fetch 传输）与 `fileService` 的上传路径
 * （XMLHttpRequest 传输，需要上传进度事件）**各自实现了一遍**
 * 「鉴权头 + 401 + 错误归一化」。
 *
 * 后果：两条路径的文案、跳转时机、错误形态会漂移 ——
 * 「上传时登录过期」和「普通请求时登录过期」表现不同。
 *
 * 修法：抽出三个 transport 无关的函数
 * - `buildRequestHeaders()` —— 鉴权头 + JSON Content-Type
 * - `settleResponse(status, raw, opts)` —— 401 / 非 2xx 归一化
 * - `timeoutError(ms)` —— 统一超时文案
 * 两种 transport 都调它们。
 */

const API_CLIENT = readFileSync(
  resolve(__dirname, '../apiClient.ts'),
  'utf8',
);
const FILE_SERVICE = readFileSync(
  resolve(__dirname, '../fileService.ts'),
  'utf8',
);

describe('共用函数已导出', () => {
  it('buildRequestHeaders / settleResponse / timeoutError 都是 export', () => {
    expect(API_CLIENT).toMatch(/export function buildRequestHeaders/);
    expect(API_CLIENT).toMatch(/export function settleResponse/);
    expect(API_CLIENT).toMatch(/export function timeoutError/);
  });
});

describe('apiFetch 使用共用函数', () => {
  it('不再自己写 401 分支', () => {
    // 只允许出现在 settleResponse 内部一次
    const occurrences = (API_CLIENT.match(/status === 401/g) ?? []).length;
    expect(occurrences).toBeLessThanOrEqual(1);
  });

  it('调用 settleResponse', () => {
    expect(API_CLIENT).toMatch(/settleResponse\(response\.status/);
  });

  it('超时走 timeoutError', () => {
    expect(API_CLIENT).toContain('throw timeoutError(timeoutMs)');
  });
});

describe('XHR 上传路径使用共用函数', () => {
  it('用 buildRequestHeaders 而不是手写 authHeaders', () => {
    expect(FILE_SERVICE).toContain('buildRequestHeaders()');
    expect(FILE_SERVICE).not.toContain('authHeaders()');
  });

  it('用 settleResponse 归一化', () => {
    expect(FILE_SERVICE).toContain('settleResponse(xhr.status');
  });

  it('不再自己写 401 分支', () => {
    const code = FILE_SERVICE.split('\n')
      .filter((l) => !l.trim().startsWith('//'))
      .join('\n');
    expect(code).not.toContain('xhr.status === 401');
  });

  it('超时走 timeoutError', () => {
    expect(FILE_SERVICE).toContain('timeoutError(');
  });
});

describe('行为等价性（端到端）', () => {
  let settleResponse: typeof import('../apiClient').settleResponse;
  let timeoutError: typeof import('../apiClient').timeoutError;
  let buildRequestHeaders: typeof import('../apiClient').buildRequestHeaders;

  beforeEach(async () => {
    vi.resetModules();
    localStorage.setItem('auth_token', 'tok-123');
    const mod = await import('../apiClient');
    settleResponse = mod.settleResponse;
    timeoutError = mod.timeoutError;
    buildRequestHeaders = mod.buildRequestHeaders;
  });

  afterEach(() => {
    localStorage.clear();
    vi.restoreAllMocks();
  });

  it('401 抛 ApiError 且 status 是 401', () => {
    let caught: unknown;
    try {
      settleResponse(401, JSON.stringify({ detail: '令牌失效' }));
    } catch (e) {
      caught = e;
    }
    expect(caught).toBeInstanceOf(Error);
    expect((caught as { status: number }).status).toBe(401);
  });

  it('401 优先于通用错误文案', () => {
    let caught: { message?: string } | undefined;
    try {
      settleResponse(401, '', { errorMessage: '自定义文案' });
    } catch (e) {
      caught = e as { message?: string };
    }
    expect(caught?.message).toContain('自定义文案');
  });

  it('skip401 时 401 走普通错误分支', () => {
    let caught: { status?: number } | undefined;
    try {
      settleResponse(401, '', { skip401: true, fallbackMessage: '上传失败' });
    } catch (e) {
      caught = e as { status?: number };
    }
    // 仍然抛，但不是"登录过期"语义
    expect(caught).toBeDefined();
  });

  it('2xx 不抛', () => {
    expect(() => settleResponse(200, '{}')).not.toThrow();
    expect(() => settleResponse(204, '')).not.toThrow();
  });

  it('非 2xx 抛且带 status', () => {
    let caught: { status?: number } | undefined;
    try {
      settleResponse(500, JSON.stringify({ detail: '内部错误' }));
    } catch (e) {
      caught = e as { status?: number };
    }
    expect(caught?.status).toBe(500);
  });

  it('fallbackMessage 在无 detail 时生效', () => {
    let caught: { message?: string } | undefined;
    try {
      settleResponse(500, '', { fallbackMessage: '文件上传失败，请稍后重试' });
    } catch (e) {
      caught = e as { message?: string };
    }
    expect(caught?.message).toContain('文件上传失败');
  });

  it('timeoutError 的 status 是 0 且文案含秒数', () => {
    const err = timeoutError(120_000);
    expect(err.status).toBe(0);
    expect(err.message).toContain('120');
  });

  it('buildRequestHeaders 带鉴权头', () => {
    const headers = buildRequestHeaders();
    const hasAuth = Object.keys(headers).some(
      (k) => k.toLowerCase() === 'authorization',
    );
    expect(hasAuth).toBe(true);
  });

  it('buildRequestHeaders 按需补 JSON Content-Type', () => {
    const withJson = buildRequestHeaders(undefined, { jsonBody: true });
    const withoutJson = buildRequestHeaders();
    expect(
      Object.entries(withJson).some(
        ([k, v]) => k.toLowerCase() === 'content-type' && v.includes('json'),
      ),
    ).toBe(true);
    expect(
      Object.keys(withoutJson).some((k) => k.toLowerCase() === 'content-type'),
    ).toBe(false);
  });

  it('buildRequestHeaders 允许调用方覆盖', () => {
    const headers = buildRequestHeaders({ 'X-Custom': 'v' });
    expect(headers['X-Custom']).toBe('v');
  });
});
