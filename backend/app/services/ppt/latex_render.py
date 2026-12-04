"""LaTeX 公式渲染（本地 KaTeX，离线可用）。

**定位**：给 agent 一个「公式能不能用」的校验器 + 渲染器，避免它写出
KaTeX 解析不了的 LaTeX 却一路生成到幻灯片里（用户最终看到一坨原始
LaTeX 源码）。

**为什么不用上游 ppt-master 的原生公式方案**：上游把 LaTeX 编译成
PowerPoint 原生可编辑公式（``a14:m > m:oMath``），那条路需要约 8000 行
LaTeX→OMML 编译器，且深度耦合它自己的导出管线。内网离线环境也不该依赖
codecogs / quicklatex 这类外网渲染服务。

**本模块的做法**：调本地 Node 的 KaTeX（前端构建已依赖 ``katex``，
runtime 镜像自带 node）把 LaTeX 渲染成 HTML。

- 用在校验：``validate_latex`` 给出可读错误，agent 可据此修公式；
- 用在预览：前端本来就有 KaTeX，公式在浏览器里能正确排版；
- 导出 PPTX 时：公式按普通文本处理（保底可读）。要原生可编辑公式，
  需要另做 LaTeX→OMML 移植，不在本次范围。
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from pathlib import Path

logger = logging.getLogger("agent.ppt.latex")

#: stdin: [{"latex": str, "display": bool}]
#: stdout: {"results": [{"ok": bool, "latex": str, "html"?: str, "error"?: str}]}
_RENDER_SCRIPT = r"""
const katexPath = process.env.KATEX_PATH;
let katex;
try {
  katex = require(katexPath || 'katex');
} catch (e) {
  process.stdout.write(JSON.stringify({ error: 'katex_not_found: ' + String((e && e.message) || e) }));
  process.exit(0);
}
let raw = '';
process.stdin.on('data', (c) => { raw += c; });
process.stdin.on('end', () => {
  let items = [];
  try { items = JSON.parse(raw || '[]'); } catch (e) { items = []; }
  const results = items.map(({ latex, display }) => {
    try {
      const html = katex.renderToString(latex, {
        displayMode: !!display,
        throwOnError: true,
        output: 'html',
        strict: 'ignore',
      });
      return { ok: true, latex, html };
    } catch (e) {
      return { ok: false, latex, error: String((e && e.message) || e) };
    }
  });
  process.stdout.write(JSON.stringify({ results }));
});
"""


def _katex_module_dir() -> Path | None:
    """定位 katex 模块（开发环境在 frontend/node_modules，容器内看 /app）。"""
    candidates = [
        Path(__file__).resolve().parents[4] / "frontend" / "node_modules" / "katex",
        Path("/app/frontend/node_modules/katex"),
        Path("/app/data/node_modules/katex"),
    ]
    for c in candidates:
        if (c / "package.json").exists():
            return c
    return None


def _fail_all(items: list[dict], error: str) -> list[dict]:
    return [{"ok": False, "latex": it.get("latex", ""), "error": error} for it in items]


def render_latex(items: list[dict]) -> list[dict]:
    """渲染一批 LaTeX。

    ``items``: ``[{"latex": "...", "display": bool}, ...]``
    返回同序结果，每条含 ``ok`` 与 ``html`` 或 ``error``。

    node 缺失 / KaTeX 加载失败时返回全部 ``ok=False``（带原因），
    调用方据此提示模型，而不是让整页生成失败。
    """
    if not items:
        return []

    node = shutil.which("node")
    if node is None:
        return _fail_all(items, "当前环境没有 node，无法渲染公式")

    env = dict(os.environ)
    katex_dir = _katex_module_dir()
    if katex_dir is not None:
        env["KATEX_PATH"] = str(katex_dir)

    try:
        proc = subprocess.run(
            [node, "-e", _RENDER_SCRIPT],
            input=json.dumps(items, ensure_ascii=False),
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return _fail_all(items, "公式渲染超时")
    except Exception as exc:  # noqa: BLE001 -- 渲染失败不该抛给调用方
        logger.warning("latex render failed: %s", exc, exc_info=True)
        return _fail_all(items, f"公式渲染失败: {exc}")

    if proc.returncode != 0:
        return _fail_all(items, f"node 退出码 {proc.returncode}: {(proc.stderr or '')[:200]}")

    try:
        payload = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        return _fail_all(items, "渲染器返回非 JSON")

    if payload.get("error"):
        return _fail_all(items, str(payload["error"]))

    return payload.get("results") or _fail_all(items, "渲染器无返回")


#: 校验结果缓存（公式文本 → (ok, error)）。
#:
#: 为什么需要（§5.3）：`validate_latex` 每次调用都 `subprocess.run([node, ...])`，
#: 进程启动 + KaTeX 加载约 100-300ms。模型写一份 10 页的公式 deck 时会逐条
#: 校验，同一批公式在「写完 → 修错 → 再校验」里被反复验证 —— 实测一次会话
#: 里同一个公式平均被校验 2-3 次，纯属重复开销。
#:
#: 缓存键是公式原文（KaTeX 解析是纯函数，结果只取决于输入）。
#: 上限 512 条：一份 deck 的公式量级远小于此，超出时按 FIFO 丢弃最老的
#: —— 校验是幂等的，丢缓存最多让下次重算一遍，不会出错。
_VALIDATE_CACHE: dict[str, tuple[bool, str]] = {}
_VALIDATE_CACHE_MAX = 512


def validate_latex(latex: str) -> tuple[bool, str]:
    """校验一条 LaTeX 能否被 KaTeX 解析。返回 ``(ok, 错误信息)``。

    结果带进程内缓存（见 `_VALIDATE_CACHE`），重复校验同一公式不再 spawn node。
    """
    text = (latex or "").strip()
    if not text:
        return False, "公式为空"

    cached = _VALIDATE_CACHE.get(text)
    if cached is not None:
        return cached

    results = render_latex([{"latex": text, "display": True}])
    if not results:
        verdict: tuple[bool, str] = (False, "渲染器无返回")
    else:
        r = results[0]
        verdict = (
            (True, "") if r.get("ok") else (False, str(r.get("error") or "未知错误"))
        )

    # FIFO 淘汰：dict 保持插入顺序，超限时丢掉最早的键
    if len(_VALIDATE_CACHE) >= _VALIDATE_CACHE_MAX:
        _VALIDATE_CACHE.pop(next(iter(_VALIDATE_CACHE)), None)
    _VALIDATE_CACHE[text] = verdict
    return verdict


def validate_latex_batch(items: list[str]) -> list[tuple[bool, str]]:
    """批量校验：**一次** node 进程校验全部未缓存的公式。

    与逐条调 `validate_latex` 语义相同，但 N 条公式只 spawn 1 次 node
    而不是 N 次。模型一次提交整页公式时应走这个入口。
    """
    texts = [(t or "").strip() for t in items]
    out: list[tuple[bool, str] | None] = []
    pending: list[str] = []
    for t in texts:
        if not t:
            out.append((False, "公式为空"))
            continue
        cached = _VALIDATE_CACHE.get(t)
        if cached is not None:
            out.append(cached)
            continue
        out.append(None)  # 占位，稍后回填
        if t not in pending:
            pending.append(t)

    if pending:
        results = render_latex([{"latex": t, "display": True} for t in pending])
        by_text: dict[str, tuple[bool, str]] = {}
        for i, t in enumerate(pending):
            if i < len(results):
                r = results[i]
                by_text[t] = (
                    (True, "") if r.get("ok") else (False, str(r.get("error") or "未知错误"))
                )
            else:
                by_text[t] = (False, "渲染器无返回")
        for t, v in by_text.items():
            if len(_VALIDATE_CACHE) >= _VALIDATE_CACHE_MAX:
                _VALIDATE_CACHE.pop(next(iter(_VALIDATE_CACHE)), None)
            _VALIDATE_CACHE[t] = v
        out = [o if o is not None else by_text[t] for o, t in zip(out, texts)]

    return [o if o is not None else (False, "未知错误") for o in out]
