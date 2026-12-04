/**
 * 复制文本到剪贴板（HTTP 局域网 IP 也能用）。
 *
 * `navigator.clipboard.writeText` 只在安全上下文（HTTPS / localhost）可用；
 * 内网部署走 `http://192.168.x.x` 时直接抛错，旧代码只弹「复制失败，
 * 请手动选中文本复制」——用户根本复制不了。这里加 execCommand fallback，
 * 用临时 textarea + document.execCommand('copy') 兼容非安全上下文。
 */
export async function copyText(text: string): Promise<boolean> {
  // 1) 现代 API（安全上下文）
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      /* 落到 fallback */
    }
  }
  // 2) 传统 execCommand（HTTP IP / 老浏览器）
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.top = '-9999px';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    ta.setSelectionRange(0, text.length);
    const ok = document.execCommand('copy');
    document.body.removeChild(ta);
    return ok;
  } catch {
    return false;
  }
}
