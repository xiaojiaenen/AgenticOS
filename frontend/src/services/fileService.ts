import {
  apiFetch,
  ApiError,
  buildRequestHeaders,
  settleResponse,
  timeoutError,
} from './apiClient';

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '');
const UPLOAD_ENDPOINT = `${API_BASE_URL}/api/v1/files/upload`;

export type UploadedFile = {
  filename: string;
  size: number;
  mime_type: string;
  file_path: string;
  /**
   * 相对会话工作区的路径（如 `uploads/报告.docx`）。
   * **发送消息时必须带上**：作用域文件工具只接受工作区内路径，
   * 绝对路径（容器内 /app/...）会被拒绝 —— 之前漏了这个字段，
   * 模型拿到的就是绝对路径，file_to_md 全部报"路径必须位于 workspace 内"。
   */
  rel_path?: string | null;
};

/**
 * 上传一个文件。
 *
 * 传 `onProgress` 时改走 XMLHttpRequest：fetch 的请求体没有进度事件，
 * 只有 XHR 的 `upload.onprogress` 能给出真实字节进度（岛上传进度条的
 * 数据源）。不传时保持原来的 apiFetch 路径不变。
 *
 * `sessionId` 用于把文件落到会话工作区：后端只有收到 session_id 才会返回
 * `rel_path`（工作区相对路径）。文档类工具只接受工作区内路径，缺少它时
 * 模型拿到绝对路径会导致 file_to_md 报「路径必须位于 workspace 内」。
 */
export async function uploadFile(
  file: File,
  onProgress?: (fraction: number) => void,
  sessionId?: string | null,
  signal?: AbortSignal,
): Promise<UploadedFile> {
  if (signal?.aborted) {
    throw new DOMException('Upload aborted', 'AbortError');
  }
  const formData = new FormData();
  formData.append('file', file);
  if (sessionId) formData.append('session_id', sessionId);

  if (!onProgress) {
    return apiFetch<UploadedFile>(
      UPLOAD_ENDPOINT,
      {
        method: 'POST',
        body: formData,
        signal,
        timeoutMs: 120_000, // 大文件上传放宽超时
      },
      '文件上传失败',
    );
  }

  return new Promise<UploadedFile>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const onAbort = () => xhr.abort();
    signal?.addEventListener('abort', onAbort, { once: true });
    const cleanup = () => signal?.removeEventListener('abort', onAbort);

    xhr.open('POST', UPLOAD_ENDPOINT);
    xhr.timeout = 120_000;
    // 鉴权头走共用构造函数（§5.4）：与 `apiFetch` 同一份实现，避免
    // 「上传时登录过期」与「普通请求时登录过期」表现不一致。
    // 其余头交给浏览器（multipart 边界不能手写）。
    for (const [name, value] of Object.entries(buildRequestHeaders())) {
      xhr.setRequestHeader(name, value);
    }
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && event.total > 0) onProgress(event.loaded / event.total);
    };
    xhr.onload = () => {
      cleanup();
      // 401 / 非 2xx 的归一化交给共用函数（与 apiFetch 同一份实现）
      try {
        settleResponse(xhr.status, xhr.responseText, {
          fallbackMessage: '文件上传失败，请稍后重试',
        });
      } catch (err) {
        reject(err);
        return;
      }
      try {
        resolve(JSON.parse(xhr.responseText) as UploadedFile);
      } catch {
        reject(new ApiError(xhr.status, null, '文件上传失败：响应不是有效 JSON'));
      }
    };
    xhr.onabort = () => {
      cleanup();
      reject(new DOMException('Upload aborted', 'AbortError'));
    };
    xhr.onerror = () => {
      cleanup();
      reject(new ApiError(0, null, '文件上传失败：网络错误'));
    };
    xhr.ontimeout = () => {
      cleanup();
      reject(timeoutError(120_000));
    };
    xhr.send(formData);
  });
}

export async function uploadFiles(
  files: File[],
  onProgress?: (fileIndex: number, fraction: number) => void,
  sessionId?: string | null,
  signal?: AbortSignal,
): Promise<UploadedFile[]> {
  return Promise.all(
    files.map((file, index) =>
      uploadFile(
        file,
        onProgress ? (fraction) => onProgress(index, fraction) : undefined,
        sessionId,
        signal,
      ),
    ),
  );
}

// ---------------------------------------------------------------------------
// 透明加密诊断
// ---------------------------------------------------------------------------


/** 文件头魔数判定（纯前端版本，不发网络请求，用于即时反馈） */
const PLAIN_MAGIC: { bytes: number[]; label: string }[] = [
  { bytes: [0x50, 0x4b, 0x03, 0x04], label: 'OOXML 明文（xlsx / docx / pptx）' },
  { bytes: [0xd0, 0xcf, 0x11, 0xe0], label: 'OLE2 明文（xls / doc / ppt）' },
  { bytes: [0x25, 0x50, 0x44, 0x46], label: 'PDF 明文' },
  { bytes: [0x50, 0x4b, 0x05, 0x06], label: 'zip 空归档' },
];

/**
 * 本地判定浏览器读到的字节是不是明文，不发任何请求。
 * 用于拖入文件时立刻给出提示，避免用户白等一次上传。
 */
export async function probeLocally(file: File): Promise<{
  kind: 'plain' | 'cipher' | 'empty';
  detail: string;
  head: string;
}> {
  if (file.size === 0) {
    return { kind: 'empty', detail: '空文件', head: '' };
  }
  const buf = await file.slice(0, 16).arrayBuffer();
  const head = Array.from(new Uint8Array(buf));

  for (const m of PLAIN_MAGIC) {
    if (m.bytes.every((b, i) => head[i] === b)) {
      return {
        kind: 'plain',
        detail: m.label,
        head: head.map((b) => b.toString(16).toUpperCase().padStart(2, '0')).join(' '),
      };
    }
  }
  return {
    kind: 'cipher',
    detail: '未知魔数（可能是密文）',
    head: head.map((b) => b.toString(16).toUpperCase().padStart(2, '0')).join(' '),
  };
}
