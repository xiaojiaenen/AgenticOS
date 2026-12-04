import { describe, it, expect, vi, beforeEach } from 'vitest';

/**
 * 回归：`getSessionArtifacts` 必须去重（§5.3）。
 *
 * 背景：切换会话时 `useChatSessions.loadSessionMessages` 与 `Chat.tsx` 的
 * 产物恢复 effect 会**各打一次**同一个 `GET /sessions/{id}/artifacts`，
 * 两次返回完全相同的数据。
 *
 * 修法：in-flight 复用 + 1.5s 短 TTL。用短 TTL 而非长期缓存是因为制品在
 * 生成过程中会变；`artifact_ready` 事件会主动失效。
 */

const fetchMock = vi.fn();

vi.mock('../apiClient', () => ({
  apiFetch: (...args: unknown[]) => fetchMock(...args),
  ApiError: class extends Error {},
  handleUnauthorized: () => undefined,
}));

vi.mock('../backendMessageMapper', () => ({
  mapBackendMessages: (m: unknown) => m,
  unwrapChartMessage: (m: unknown) => m,
}));

describe('getSessionArtifacts 去重', () => {
  beforeEach(async () => {
    fetchMock.mockReset();
    const mod = await import('../agent/api');
    mod.invalidateSessionArtifacts();
  });

  it('并发调用只发一次请求（in-flight 复用）', async () => {
    fetchMock.mockResolvedValue({ ppt_artifact: null, sheet_artifact: null });
    const { getSessionArtifacts } = await import('../agent/api');

    const [a, b, c] = await Promise.all([
      getSessionArtifacts('s1'),
      getSessionArtifacts('s1'),
      getSessionArtifacts('s1'),
    ]);

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(a).toEqual(b);
    expect(b).toEqual(c);
  });

  it('TTL 内的顺序调用复用结果', async () => {
    fetchMock.mockResolvedValue({ ppt_artifact: null });
    const { getSessionArtifacts } = await import('../agent/api');

    await getSessionArtifacts('s2');
    await getSessionArtifacts('s2');
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('不同会话各发一次', async () => {
    fetchMock.mockResolvedValue({});
    const { getSessionArtifacts } = await import('../agent/api');

    await getSessionArtifacts('s3');
    await getSessionArtifacts('s4');
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('invalidate 后重新请求（产物变更场景）', async () => {
    fetchMock.mockResolvedValue({});
    const { getSessionArtifacts, invalidateSessionArtifacts } = await import('../agent/api');

    await getSessionArtifacts('s5');
    expect(fetchMock).toHaveBeenCalledTimes(1);

    invalidateSessionArtifacts('s5');
    await getSessionArtifacts('s5');
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('请求失败不缓存（下次仍会重试）', async () => {
    fetchMock.mockRejectedValueOnce(new Error('boom'));
    const { getSessionArtifacts } = await import('../agent/api');

    await expect(getSessionArtifacts('s6')).rejects.toThrow('boom');

    fetchMock.mockResolvedValueOnce({});
    await getSessionArtifacts('s6');
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});
