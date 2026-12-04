/**
 * 登录/注册成功后的回跳目标归一化。
 *
 * 生成站点的 SDK 用 `location.href`（**绝对 URL**）拼 `/login?redirect=...`，
 * 但登录后回跳只允许站内相对路径：绝对 URL 需要校验同源后转成 path 形式，
 * 否则会被当成不安全目标丢弃、用户登录后掉进 AgenticOS 工作台。
 */
export function normalizeRedirectTarget(raw: string | null | undefined, origin: string): string | null {
  const value = (raw ?? "").trim();
  if (!value) return null;
  // 协议相对 URL（//evil.com）明确拒绝
  if (value.startsWith("//")) return null;
  // 站内相对路径：原样使用
  if (value.startsWith("/")) return value;
  try {
    const url = new URL(value, origin);
    // 只允许同源绝对 URL，并转成 path 形式（保留 query 与 hash）
    if (url.origin === origin) {
      return `${url.pathname}${url.search}${url.hash}`;
    }
  } catch {
    /* 非法 URL：当作不可用 */
  }
  return null;
}
