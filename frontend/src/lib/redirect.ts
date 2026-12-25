/**
 * 登录/注册成功后的回跳目标归一化。
 *
 * 生成站点的 SDK 用 `location.href`（**绝对 URL**）拼 `/login?redirect=...`，
 * 但登录后回跳只允许站内相对路径：绝对 URL 需要校验同源后转成 path 形式，
 * 否则会被当成不安全目标丢弃、用户登录后掉进 AgenticOS 工作台。
 *
 * 独立部署的 AgenticOS Search 门户通过 `VITE_SSO_REDIRECT_ORIGINS`（逗号分隔）
 * 登记为可信外部回跳目标：命中时保留绝对 URL，由登录页整页跳转并附带平台 token。
 */
const DEFAULT_SSO_REDIRECT_ORIGINS = "http://127.0.0.1:4433,http://localhost:4433";

function trustedExternalOrigins(): string[] {
  const raw =
    (import.meta.env.VITE_SSO_REDIRECT_ORIGINS as string | undefined) ?? DEFAULT_SSO_REDIRECT_ORIGINS;
  return raw
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
}

export function isTrustedExternalRedirect(raw: string | null | undefined, origin: string): boolean {
  const value = (raw ?? "").trim();
  if (!value || value.startsWith("//")) return false;
  try {
    const url = new URL(value, origin);
    return url.origin !== origin && trustedExternalOrigins().includes(url.origin);
  } catch {
    return false;
  }
}

export function normalizeRedirectTarget(raw: string | null | undefined, origin: string): string | null {
  const value = (raw ?? "").trim();
  if (!value) return null;
  // 协议相对 URL（//evil.com）明确拒绝
  if (value.startsWith("//")) return null;
  // 站内相对路径：原样使用
  if (value.startsWith("/")) return value;
  try {
    const url = new URL(value, origin);
    // 同源绝对 URL 转成 path 形式（保留 query 与 hash）
    if (url.origin === origin) {
      return `${url.pathname}${url.search}${url.hash}`;
    }
    // 可信外部回跳（如独立部署的搜索门户）：保留绝对 URL
    if (trustedExternalOrigins().includes(url.origin)) {
      return url.toString();
    }
  } catch {
    /* 非法 URL：当作不可用 */
  }
  return null;
}
