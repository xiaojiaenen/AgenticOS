/**
 * 回归：登录后回跳目标归一化。
 *
 * 生成站点的 SDK 用 location.href（绝对 URL）拼 /login?redirect=...，
 * 若只接受相对路径，登录成功后会丢掉回跳目标、直接进 AgenticOS 工作台
 * （用户实测："在生成的网站里面登录，进入的还是 AgenticOS"）。
 */
import { describe, expect, it } from 'vitest';
import { normalizeRedirectTarget } from '../redirect';

const ORIGIN = 'http://192.168.159.11:10008';

describe('normalizeRedirectTarget', () => {
  it('站内相对路径原样保留', () => {
    expect(normalizeRedirectTarget('/sites/u1_x/', ORIGIN)).toBe('/sites/u1_x/');
  });

  it('同源绝对 URL 归一化为相对路径（保留 query 与 hash）', () => {
    expect(
      normalizeRedirectTarget(`${ORIGIN}/sites/u1_x/#/`, ORIGIN),
    ).toBe('/sites/u1_x/#/');
    expect(
      normalizeRedirectTarget(`${ORIGIN}/sites/u1_x/?a=1#/post`, ORIGIN),
    ).toBe('/sites/u1_x/?a=1#/post');
  });

  it('跨域 / 协议相对 / 非法值一律拒绝', () => {
    expect(normalizeRedirectTarget('https://evil.com/x', ORIGIN)).toBeNull();
    expect(normalizeRedirectTarget('//evil.com/x', ORIGIN)).toBeNull();
    expect(normalizeRedirectTarget('javascript:alert(1)', ORIGIN)).toBeNull();
    expect(normalizeRedirectTarget('', ORIGIN)).toBeNull();
    expect(normalizeRedirectTarget(null, ORIGIN)).toBeNull();
  });
});
