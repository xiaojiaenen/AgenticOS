import type { Session } from '../types';
import type { AgentSessionListItem } from '../services/agentService';

/** 本地缓存最多保留的会话数（与 useChatSessions 的持久化上限一致） */
export const MAX_SESSIONS = 24;

/**
 * 解析后端时间串。
 *
 * 后端（`AppDateTime`）返回的时间串**不带时区偏移**，如 `2024-01-15T08:30:00`。
 * ES 规范对这种串按**运行环境的本地时区**解析 —— 于是同一个会话在 UTC 服务器
 * 和 UTC+8 浏览器上会得到差 8 小时的时间戳（CI 跑在 UTC，本地跑在 +08:00，
 * 同一个测试两种结果）。这里统一补上 `+08:00`（平台约定的业务时区，与后端
 * `APP_TIMEZONE` 一致），让所有客户端看到同一个时间。
 */
const NAIVE_DATETIME = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/;

export function parseBackendTime(value: string | null | undefined): number | null {
  if (!value) return null;
  // 无时区：按平台业务时区解析，而不是按浏览器本地时区
  const normalized = NAIVE_DATETIME.test(value) ? `${value.replace(' ', 'T')}+08:00` : value;
  const ms = new Date(normalized).getTime();
  return Number.isNaN(ms) ? null : ms;
}

/**
 * 后端 session 列表项 → 前端 Session 纯转换。
 * messages 置空：消息在选中会话时按需加载（loadSessionMessages）。
 *
 * 标题取自后端 `title`（首条用户消息摘录）。注意：后端的 `summary` 字段是
 * wuwei 上下文压缩摘要，正常运行为空，不能当标题用；早期版本拿它兜底导致
 * 刷新后标题统一变成智能体名（如"通用助手"）。
 */
export function convertBackendSession(s: AgentSessionListItem): Session {
  return {
    id: s.session_id,
    title: s.title || s.summary || '新对话',
    messages: [],
    createdAt: parseBackendTime(s.created_at) ?? Date.now(),
    updatedAt: parseBackendTime(s.updated_at) ?? Date.now(),
    summary: s.summary,
    messageCount: s.message_count,
    mode: (s.metadata?.response_mode as Session['mode']) || undefined,
    agentProfileId: (s.metadata?.agent_profile_id as number) ?? undefined,
    agentProfileSlug: (s.metadata?.agent_profile_slug as string) ?? undefined,
    agentName: (s.metadata?.agent_profile_name as string) ?? undefined,
  };

}

/**
 * 把本地（localStorage 缓存或内存中的）会话信息合并进后端转换结果。
 *
 * - `keepMessagesOnly: true`：仅当本地会话有消息时才覆盖 messages/title/mode/agentProfileId
 *   （loadFromBackend 的缓存合并、refreshSessions 的 prev 合并用这个语义）
 * - `keepMessagesOnly: false`：只要本地存在该会话就覆盖 title/mode/agentProfileId，
 *   messages 仅在本地非空时保留（loadFromBackend 的 prev 合并用这个语义）
 */
export function mergeLocalIntoConverted(
  converted: Session[],
  local: Session[],
  { keepMessagesOnly = false }: { keepMessagesOnly?: boolean } = {},
): Session[] {
  const localMap = new Map(local.map(s => [s.id, s]));
  return converted.map((s) => {
    const existing = localMap.get(s.id);
    if (!existing) return s;
    if (keepMessagesOnly && existing.messages.length === 0) return s;
    // 消息取舍：后端是 source of truth，但本地可能包含刚发出、尚未同步的消息。
    // 取「更完整」的一方：后端条数 >= 本地就用后端（修复旧缓存只有 1 条 user、
    // 覆盖掉后端 18 条历史的问题）；本地更多（有未同步新消息）才保留本地。
    const backendMessages = s.messages ?? [];
    const localMessages = existing.messages ?? [];
    const messages = backendMessages.length >= localMessages.length ? backendMessages : localMessages;
    // 标题以后端为准（首条用户消息摘录）；本地仅在后端还没有真实标题时兜底，
    // 否则旧缓存里的错误标题（如智能体名）会一直粘住
    const backendTitle = s.title && s.title !== '新对话' ? s.title : '';
    return {
      ...s,
      messages,
      title: backendTitle || existing.title || s.title,
      mode: existing.mode || s.mode,
      agentProfileId: existing.agentProfileId ?? s.agentProfileId,
    };
  });
}

/**
 * 后端列表 + 本地未同步会话（尚未到达后端的新建会话）→ 最终会话列表：
 * 本地独有的会话前置保留，整体截断到 MAX_SESSIONS。
 */
export function reconcileBackendWithLocal(converted: Session[], prev: Session[]): Session[] {
  const backendIds = new Set(converted.map(s => s.id));
  const result = [...converted];
  for (const s of prev) {
    if (!backendIds.has(s.id)) {
      result.unshift(s);
    }
  }
  return result.slice(0, MAX_SESSIONS);
}
