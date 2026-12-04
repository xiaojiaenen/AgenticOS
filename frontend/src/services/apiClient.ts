import { authHeaders, clearAuthSession } from './authTokenStore';
import { localizeError } from '../lib/errors';

export const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '');

/** 统一 API 错误：status（0 = 网络/超时）、detail（原始错误负载）、message（面向用户的信息） */
export class ApiError extends Error {
  status: number;
  detail: unknown;

  constructor(status: number, detail: unknown, message: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
  }
}

export const DEFAULT_TIMEOUT_MS = 30_000;

export type ApiFetchOptions = RequestInit & {
  /** 超时毫秒数（AbortSignal 实现），默认 30s；传 0 或 Infinity 可禁用 */
  timeoutMs?: number;
  /** 响应解析方式，默认 json */
  responseType?: 'json' | 'text' | 'blob';
  /** 为 true 时不触发 401 全局处理（清 token + 跳 /login），供登录/注册等端点使用 */
  skip401?: boolean;
};

function parseErrorPayload(raw: string): string | null {
  if (!raw) return null;
  try {
    const payload = JSON.parse(raw);
    if (typeof payload?.detail === 'string') return payload.detail;
    if (typeof payload?.detail?.message === 'string') return payload.detail.message;
  } catch {
    if (raw) return raw;
  }
  return null;
}

let redirectingToLogin = false;

// ── transport 无关的共用逻辑（§5.4）──────────────────────────────────
//
// 为什么需要：`apiFetch`（fetch 传输）与 `fileService` 的上传路径
// （XMLHttpRequest 传输，需要上传进度）各自实现了一遍「鉴权头 + 401 +
// 错误归一化」。两条路径的文案、跳转时机、错误形态必须一致，否则
// 「上传时登录过期」和「普通请求时登录过期」表现不同。
//
// 下面三个函数把这份逻辑抽出来，两种 transport 都调它们。

/** 构造带鉴权头的请求头（两种 transport 共用）。 */
export function buildRequestHeaders(
  extra?: HeadersInit | Record<string, string> | null,
  opts: { jsonBody?: boolean } = {},
): Record<string, string> {
  return {
    ...authHeaders(),
    // JSON 字符串 body 自动补 Content-Type；否则浏览器默认 text/plain，
    // FastAPI 会因无法解析 body 返回 422（llm-providers 新建失败即此因）
    ...(opts.jsonBody ? { 'Content-Type': 'application/json' } : {}),
    ...((extra as Record<string, string>) || {}),
  };
}

/**
 * 把一次已完成的响应归一成「成功值」或抛 `ApiError`（两种 transport 共用）。
 *
 * 调用方负责先拿到 `status` 与原始文本（fetch 用 `response.text()`，
 * XHR 用 `xhr.responseText`），剩下的一致性判断全在这里。
 */
export function settleResponse(
  status: number,
  raw: string,
  opts: {
    skip401?: boolean;
    errorMessage?: string;
    /** 成功时的默认文案（如「上传失败」） */
    fallbackMessage?: string;
  } = {},
): void {
  const { skip401, errorMessage, fallbackMessage } = opts;

  if (status === 401 && !skip401) {
    const detail = parseErrorPayload(raw);
    handleUnauthorized();
    throw new ApiError(
      401,
      detail ?? (raw || null),
      localizeError(detail, errorMessage || '登录已过期，请重新登录'),
    );
  }

  if (status < 200 || status >= 300) {
    const detail = parseErrorPayload(raw);
    throw new ApiError(
      status,
      detail ?? (raw || null),
      localizeError(detail, errorMessage || fallbackMessage || '操作失败，请稍后重试'),
    );
  }
}

/** 超时错误的统一形态（两种 transport 共用文案）。 */
export function timeoutError(timeoutMs: number): ApiError {
  return new ApiError(
    0,
    null,
    `请求超时（${Math.round(timeoutMs / 1000)}s），请检查网络后重试`,
  );
}

/**
 * 401 跳转登录页的目标 URL：带上原始 pathname(+search) 作为 `from` 查询参数，
 * 登录成功后读取它回到原页面（ProtectedRoute 的 state.from 是另一条路径，
 * 硬跳转不会带 state，因此必须靠 query 兜底）。
 */
export function buildLoginRedirectUrl(fromPath: string): string {
  const from = fromPath.startsWith('/') ? fromPath : `/${fromPath}`;
  return `/login?from=${encodeURIComponent(from)}`;
}

export function handleUnauthorized(): void {
  clearAuthSession();
  const { pathname, search } = window.location;
  if (!redirectingToLogin && pathname !== '/login' && pathname !== '/signup') {
    redirectingToLogin = true;
    window.location.assign(buildLoginRedirectUrl(`${pathname}${search}`));
  }
}

function combineSignals(
  external: AbortSignal | null | undefined,
  controller: AbortController,
): () => void {
  if (!external) return () => {};
  if (external.aborted) {
    controller.abort();
    return () => {};
  }
  const onAbort = () => controller.abort();
  external.addEventListener('abort', onAbort, { once: true });
  return () => external.removeEventListener('abort', onAbort);
}

/**
 * 统一 fetch 实例：
 *  - 自动注入 Authorization header（读 authService 的 token 存储）
 *  - 统一超时（AbortSignal，默认 30s，可传 timeoutMs 覆盖）
 *  - 401 统一处理（清 token + 跳 /login；可用 skip401 关闭）
 *  - 错误归一化为 ApiError{status, detail, message}
 */
export async function apiFetch<T>(
  url: string,
  options: ApiFetchOptions = {},
  errorMessage?: string,
): Promise<T> {
  const { timeoutMs = DEFAULT_TIMEOUT_MS, responseType = 'json', skip401, ...init } = options;

  const controller = new AbortController();
  const detachSignal = combineSignals(init.signal, controller);

  let timedOut = false;
  let timer: ReturnType<typeof setTimeout> | null = null;
  if (timeoutMs !== 0 && timeoutMs !== Infinity) {
    timer = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, timeoutMs);
  }

  try {
    const response = await fetch(url, {
      ...init,
      signal: controller.signal,
      headers: {
        ...authHeaders(),
        // JSON 字符串 body 自动补 Content-Type；否则浏览器默认 text/plain，
        // FastAPI 会因无法解析 body 返回 422（llm-providers 新建失败即此因）
        ...(typeof init.body === 'string' ? { 'Content-Type': 'application/json' } : {}),
        ...(init.headers || {}),
      },
    });

    // 401 / 非 2xx 的归一化交给共用函数（与 XHR 上传路径同一份实现）
    if (!response.ok) {
      const raw = await response.text().catch(() => '');
      settleResponse(response.status, raw, { skip401, errorMessage });
    }

    if (responseType === 'text') return (await response.text()) as unknown as T;
    if (responseType === 'blob') return (await response.blob()) as unknown as T;
    // 204/205 无响应体（后端 20 个 DELETE 端点均为 204）：直接返回 undefined，
    // 否则 response.json() 抛 SyntaxError，被包装成 ApiError，导致「删除成功却提示失败」
    if (response.status === 204 || response.status === 205) return undefined as unknown as T;
    return (await response.json()) as T;
  } catch (err) {
    if (err instanceof ApiError) throw err;
    if (err instanceof DOMException && err.name === 'AbortError') {
      if (timedOut) {
        throw timeoutError(timeoutMs);
      }
      throw err; // 调用方主动取消，保持 AbortError 语义
    }
    // 网络层错误（断网 / DNS / CORS）
    throw new ApiError(0, err, err instanceof Error ? err.message : '网络请求失败');
  } finally {
    if (timer) clearTimeout(timer);
    detachSignal();
  }
}


/**
 * 服务端分页版 apiFetch：解析后端响应头 X-Total-Count 作为总数。
 * 用于列表端点（知识库文档/Wiki 等）配合统一 <Pagination> 做真正的服务端分页。
 */
export async function apiFetchPaged<T>(
  url: string,
  options: ApiFetchOptions = {},
  errorMessage?: string,
): Promise<{ items: T; total: number }> {
  const { timeoutMs = DEFAULT_TIMEOUT_MS, responseType: _responseType, ...init } = options;
  const controller = new AbortController();
  const detachSignal = combineSignals(init.signal, controller);
  // 与 apiFetch 共用超时归一化语义：区分「调用方取消」与「我们自己的超时」，
  // 超时必须包装成 ApiError(status=0)，而不是把裸 AbortError 抛给调用方
  // （分页面板会把裸 AbortError 当成未处理异常，看不到可读的超时提示）。
  let timedOut = false;
  let timer: ReturnType<typeof setTimeout> | null = null;
  if (timeoutMs !== 0 && timeoutMs !== Infinity) {
    timer = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, timeoutMs);
  }
  try {
    const response = await fetch(url, {
      ...init,
      signal: controller.signal,
      headers: {
        ...authHeaders(),
        ...(typeof init.body === 'string' ? { 'Content-Type': 'application/json' } : {}),
        ...(init.headers || {}),
      },
    });
    // 401 / 非 2xx 归一化统一走 settleResponse（§5.4）
    if (!response.ok) {
      const raw = await response.text().catch(() => '');
      settleResponse(response.status, raw, { errorMessage });
    }
    const headerTotal = Number(response.headers.get('X-Total-Count') ?? '0');
    const data = (await response.json()) as T;

    // 统一分页形态（§5.4）：后端目前有四种并存形态
    //   ① X-Total-Count 响应头（knowledge）
    //   ② { items, pagination: { total, ... } }（审批中心）
    //   ③ { items, total }（users / conversations）
    //   ④ { items, count }（app_platform，无 total）
    //
    // 统一目标是 { items, total, limit, offset }。这里做**读取侧兼容**：
    // 四种形态都能正确取出 items 与 total，新端点直接返回统一形态即可，
    // 老端点无需一次性改造（那是需要改 27 个 service 的大工程）。
    // 响应头优先级最低 —— 它是旧方案，新端点不该再依赖它。
    const envelope = data as unknown;
    if (
      envelope !== null &&
      typeof envelope === 'object' &&
      !Array.isArray(envelope) &&
      'items' in (envelope as Record<string, unknown>)
    ) {
      const obj = envelope as Record<string, unknown>;
      const items = obj.items as T;
      const pagination = obj.pagination as { total?: unknown } | undefined;
      // total 依次尝试：顶层 total → pagination.total → count → 响应头
      const candidate =
        obj.total ?? pagination?.total ?? obj.count ?? (Number.isFinite(headerTotal) ? headerTotal : undefined);
      const total = typeof candidate === 'number' && Number.isFinite(candidate) ? candidate : 0;
      return { items, total };
    }

    return { items: data, total: Number.isFinite(headerTotal) ? headerTotal : 0 };
  } catch (err) {
    if (err instanceof ApiError) throw err;
    if (err instanceof DOMException && err.name === 'AbortError') {
      if (timedOut) {
        throw new ApiError(0, null, `请求超时（${Math.round(timeoutMs / 1000)} 秒），请稍后重试`);
      }
      throw err; // 调用方主动取消，保持 AbortError 语义
    }
    throw new ApiError(0, err, err instanceof Error ? err.message : '网络请求失败');
  } finally {
    if (timer) clearTimeout(timer);
    detachSignal();
  }
}

/** 向后兼容导出：旧调用方继续使用 apiFetch 签名 */
export { apiFetch as default };
