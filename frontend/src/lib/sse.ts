/**
 * SSE 流解析工具（公开页用；主聊天路径用 @microsoft/fetch-event-source 库）。
 *
 * 为什么要抽出来：公开页此前在 PublicAgentChat.tsx 里手写了一套
 * `event:`/`data:` 解析，与主路径的 applyAgentEvent 语义不一致 ——
 * 最明显的是 `error` 事件：主路径把它当成服务端错误（抛异常/显示错误），
 * 公开页却把它当普通文本追加进回答气泡。同一份后端协议，两条路径
 * 两套解释，改协议时必然漏一处。
 *
 * 这里提供纯函数式的块解析（不碰 fetch/AbortController），公开页负责
 * 传输层与 UI 状态，事件语义由 parseSseChunk + 显式的事件处理器决定。
 */

export interface SseEvent {
  event: string;
  data: string;
}

/** 把一个 SSE 块（可能含多个 \n\n 分隔的事件）解析为事件列表。
 *  不完整的尾块由调用方缓存在 buffer 里，下次带上来。 */
export function parseSseChunk(chunk: string): { events: SseEvent[]; remainder: string } {
  const parts = chunk.split('\n\n');
  const remainder = parts.pop() ?? '';
  const events: SseEvent[] = [];

  for (const part of parts) {
    let event = 'message';
    const dataLines: string[] = [];
    for (const line of part.split('\n')) {
      if (line.startsWith('event:')) {
        event = line.slice(6).trim();
      } else if (line.startsWith('data:')) {
        // SSE 规范：data 后保留一个空格；多 data 行用 \n 连接
        dataLines.push(line.slice(5).replace(/^ /, ''));
      }
      // 忽略 comment（:开头）与 id:/retry: 字段
    }
    if (dataLines.length) {
      events.push({ event, data: dataLines.join('\n') });
    }
  }
  return { events, remainder };
}

/** 安全解析事件 data 为 JSON；失败返回 null（不抛错，坏块跳过）。 */
export function parseSseData<T = Record<string, unknown>>(data: string): T | null {
  try {
    return JSON.parse(data) as T;
  } catch {
    return null;
  }
}
