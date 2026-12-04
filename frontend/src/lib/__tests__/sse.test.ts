import { describe, it, expect } from 'vitest';
import { parseSseChunk, parseSseData } from '../sse';

describe('parseSseChunk', () => {
  it('解析单个事件', () => {
    const { events, remainder } = parseSseChunk('event: delta\ndata: {"content":"你好"}\n\n');
    expect(remainder).toBe('');
    expect(events).toHaveLength(1);
    expect(events[0].event).toBe('delta');
    expect(events[0].data).toBe('{"content":"你好"}');
  });

  it('解析一个块里的多个事件', () => {
    const chunk = 'event: session\ndata: {"session_id":"s1"}\n\nevent: done\ndata: {"usage":{}}\n\n';
    const { events } = parseSseChunk(chunk);
    expect(events.map((e) => e.event)).toEqual(['session', 'done']);
  });

  it('不完整尾块作为 remainder 返回', () => {
    const { events, remainder } = parseSseChunk('event: delta\ndata: {"content":"hel');
    expect(events).toHaveLength(0);
    expect(remainder).toBe('event: delta\ndata: {"content":"hel');
  });

  it('多 data 行用换行连接', () => {
    const { events } = parseSseChunk('event: delta\ndata: {"a":\ndata: 1}\n\n');
    expect(events[0].data).toBe('{"a":\n1}');
  });

  it('忽略注释与 id 字段', () => {
    const { events } = parseSseChunk(': keepalive\nid: 42\nevent: delta\ndata: {"x":1}\n\n');
    expect(events).toHaveLength(1);
    expect(events[0].event).toBe('delta');
  });

  it('无 event 字段时默认 message', () => {
    const { events } = parseSseChunk('data: {"x":1}\n\n');
    expect(events[0].event).toBe('message');
  });

  it('data 后的单个空格被去掉', () => {
    const { events } = parseSseChunk('event: delta\ndata: {"content":"x"}\n\n');
    expect(events[0].data).toBe('{"content":"x"}');
  });
});

describe('parseSseData', () => {
  it('正常 JSON', () => {
    expect(parseSseData('{"content":"hi"}')).toEqual({ content: 'hi' });
  });

  it('坏 JSON 返回 null 而不抛错', () => {
    expect(parseSseData('not-json')).toBeNull();
  });

  it('空字符串返回 null', () => {
    expect(parseSseData('')).toBeNull();
  });
});
