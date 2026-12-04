from __future__ import annotations

import asyncio
import re
from pathlib import Path
import uuid
from typing import Any

from app.core.timezone import isoformat_app_timezone


def _fix_attribute_quote_conflicts(svg: str) -> str:
    """修复「属性值内部又出现同种引号」导致的非法 XML。

    真实故障（用户报"PPT 导出每页都空白"）：模型写出

        font-family=''Noto Serif SC','Playfair Display',serif'

    —— 外层用单引号包属性值，值内部又嵌了 `'Noto Serif SC'`。XML 解析器
    读到第一个内层单引号就认定属性结束，后面的 `Noto Serif SC` 成了游离
    token，整个文档 not well-formed。下游 `ET.parse` 直接抛错 →
    ``Skipping slide N due to SVG parse error`` → 导出的 pptx 每页空白。

    （``sanitize_svg_xml`` 原本只处理**文本内容**里的 ``&``/``<``，
    属性值里的引号冲突没人管，所以这类 SVG 能落库、能预览，就是导不出。）

    做法：手写一个标签内扫描器（比正则可靠，能正确处理连续引号）：

      * 进入 ``<tag`` 后，读属性名，遇到 ``=`` 再读引号定界符；
      * 定界符是 ``'`` 时，值**一直吃到「后面紧跟空白或 > 的那个 '」**
        （正常属性值的结束引号后面必然是空格、``/`` 或 ``>``；而内层
        引号后面跟的是字母或逗号，据此区分）；
      * 不是结束引号的那些内层引号，替换成 ``&apos;`` / ``&quot;``。
    """
    if "'" not in svg and '"' not in svg:
        return svg

    out: list[str] = []
    i = 0
    n = len(svg)
    in_tag = False
    while i < n:
        ch = svg[i]
        if ch == "<":
            in_tag = True
            out.append(ch)
            i += 1
            continue
        if ch == ">":
            in_tag = False
            out.append(ch)
            i += 1
            continue
        if not in_tag:
            out.append(ch)
            i += 1
            continue

        # 在标签内：检查是否是一个 quotename="..." / 'value...' 的开头
        if ch in ("'", '"'):
            # 判断这个引号是「值定界符」还是刚读到的属性名结尾（罕见）
            # 向前看：值结束引号后面必须是 空白 / '/' / '>' / 结尾
            quote = ch
            j = i + 1
            buf: list[str] = []
            while j < n:
                cj = svg[j]
                if cj == quote:
                    nxt = svg[j + 1] if j + 1 < n else ""
                    if nxt in ("", " ", "\t", "\n", "\r", "/", ">"):
                        # 这是真正的结束引号
                        break
                    # 内层引号 → 转义
                    buf.append("&apos;" if quote == "'" else "&quot;")
                    j += 1
                    continue
                buf.append(cj)
                j += 1
            out.append(quote)
            out.append("".join(buf))
            if j < n:
                out.append(quote)  # 结束引号
                j += 1
            i = j
            continue

        out.append(ch)
        i += 1

    return "".join(out)


def sanitize_svg_xml(svg: str) -> str:
    """Fix unescaped XML special characters (&, <) in SVG text/tspan content,
    and strip attribute values set to the literal string ``"undefined"``.

    LLMs often write literal ``<`` and ``&`` in human-readable text (e.g.
    "Delta E < 0.5" or "A & B"), which breaks XML parsing downstream.
    This function escapes those characters inside ``<text>`` and ``<tspan>``
    leaf content while leaving tags and attributes untouched.

    Also strips attribute-value pairs where the value is ``"undefined"``
    (e.g. ``cx="undefined"`` becomes just removed), since the LLM
    occasionally emits these for computed SVG attributes.
    """
    # Strip "undefined" attribute values first
    svg = re.sub(r'\s+\w+="undefined"', "", svg)

    # 属性值内的引号冲突（``font-family=''A','B'``）：必须在解析前修掉，
    # 否则整页 XML 非法、导出时被 skip 成空白页（见函数 docstring）。
    svg = _fix_attribute_quote_conflicts(svg)

    def _escape_content(text: str) -> str:
        parts = re.split(r"(<[^>]+>)", text)
        out: list[str] = []
        for part in parts:
            if part.startswith("<"):
                out.append(part)
            else:
                part = part.replace("&", "&amp;")
                part = part.replace("<", "&lt;")
                # Undo double-escaping of already-valid entities
                part = part.replace("&amp;amp;", "&amp;")
                part = part.replace("&amp;lt;", "&lt;")
                part = part.replace("&amp;gt;", "&gt;")
                part = part.replace("&amp;quot;", "&quot;")
                part = part.replace("&amp;apos;", "&apos;")
                out.append(part)
        return "".join(out)

    def _fix_text_elem(match: re.Match) -> str:
        full = match.group(0)
        tag_m = re.match(r"<text\b[^>]*>", full)
        if not tag_m:
            return full
        tag_open = tag_m.group(0)
        rest = full[tag_m.end() :]
        end_m = re.search(r"</text>", rest)
        if not end_m:
            return full
        content = rest[: end_m.start()]
        tag_close = end_m.group(0)
        return tag_open + _escape_content(content) + tag_close

    def _fix_tspan_elem(match: re.Match) -> str:
        full = match.group(0)
        tag_m = re.match(r"<tspan\b[^>]*>", full)
        if not tag_m:
            return full
        tag_open = tag_m.group(0)
        rest = full[tag_m.end() :]
        end_m = re.search(r"</tspan>", rest)
        if not end_m:
            return full
        content = rest[: end_m.start()]
        tag_close = end_m.group(0)
        return tag_open + _escape_content(content) + tag_close

    # Process innermost first (tspan), then text
    svg = re.sub(r"<tspan\b[^>]*>.*?</tspan>", _fix_tspan_elem, svg, flags=re.DOTALL)
    svg = re.sub(r"<text\b[^>]*>.*?</text>", _fix_text_elem, svg, flags=re.DOTALL)
    return svg

from app.db.models import PptArtifactModel
from app.db.session import create_db_session
from app.services.session_storage import dump_json, load_json

def _slide_num_key(p) -> int:
    """Extract slide number from filename like 'slide_5.svg' for numeric sorting."""
    m = re.search(r'slide_(\d+)', p.name)
    return int(m.group(1)) if m else 0


_VIEWBOX_RE = re.compile(r'viewBox\s*=\s*["\']([^"\']+)["\']', re.IGNORECASE)
_DATA_THEME_RE = re.compile(r'data-theme\s*=\s*["\']([^"\']+)["\']', re.IGNORECASE)


def min_slides() -> int:
    """最少幻灯片页数（来自配置 ``PPT_MIN_SLIDES``，默认 1）。

    以前这个阈值硬编码成 3 并散落在 4 处，导致「只做一页封面」这种合理请求
    也会被判失败，而且调整时容易漏改某处。
    """
    from app.core.config import get_settings

    return max(int(getattr(get_settings(), "ppt_min_slides", 1) or 1), 1)


def validate_svg_slides(svgs: list[str]) -> bool:
    """校验 SVG 页数与 viewBox 一致性。"""
    if len(svgs) < min_slides():
        return False
    view_boxes = set()
    for svg in svgs:
        m = _VIEWBOX_RE.search(svg)
        if m is None:
            return False
        # Normalize whitespace so "0 0 1280 720" matches "0 0 1280 720"
        vb = " ".join(m.group(1).split())
        view_boxes.add(vb)
    # All slides must share the same viewBox
    return len(view_boxes) == 1


def prepare_svg_preview(svgs: list[str], theme_name: str = "apple") -> str:
    """Wrap a list of SVG slide strings into a simple stand-alone HTML document.

    Embeds the theme's CSS tokens so ``var(--xxx)`` references resolve even if
    token substitution was skipped (e.g. unknown theme name).
    Also embeds icons from placeholders.
    """
    # Embed icons from <use data-icon="..."/> placeholders
    try:
        from app.services.ppt.svg_finalize.embed_icons import process_svg_string
        from app.core.data_path import DATA_DIR
        icons_dir = DATA_DIR / "icons"
        if icons_dir.exists():
            embedded_svgs = []
            for svg in svgs:
                processed, count = process_svg_string(svg, icons_dir)
                embedded_svgs.append(processed)
            svgs = embedded_svgs
    except Exception:
        pass  # icon embedding is optional, don't break preview

    # Safety net: load theme tokens as CSS custom properties for browser resolution.
    # If the theme is invalid/missing, fall back to "apple" to prevent
    # black-on-dark rendering (CSS var() with no definition = initial `fill: black`).
    try:
        from app.services.ppt.theme_token_resolver import load_theme_tokens
        tokens = load_theme_tokens(theme_name)
        if not tokens:
            tokens = load_theme_tokens("apple")
    except Exception:
        tokens = {}
    token_css = ""
    if tokens:
        token_lines = "\n".join(f"    {k}: {v};" for k, v in sorted(tokens.items()))
        token_css = f"""
  /* Theme tokens for CSS custom property resolution */
  :root {{
{token_lines}
  }}"""

    slides_html = "\n".join(svgs)
    return f"""<!DOCTYPE html>
<html lang="zh-CN" data-theme="{theme_name}">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<style>{token_css}
  body {{ margin:0; padding:0; background:#111; font-family:Inter,Noto Sans SC,sans-serif; }}
  body.single .deck {{ overflow:auto!important; height:auto!important; }}
  .deck {{ display:flex; flex-direction:column; align-items:center; gap:16px; padding:16px; }}
  .deck svg {{ width:100%; max-width:1280px; height:auto; display:block; border-radius:8px; box-shadow:0 4px 24px rgba(0,0,0,.4); }}
</style>
</head>
<body class="single">
<div class="deck">
{slides_html}
</div>
</body>
</html>"""


def _detect_theme_name_from_svg(svgs: list[str]) -> str:
    """Detect theme name from ``data-theme`` attribute on the first SVG element.

    Validates the theme exists on disk. Falls back to ``"apple"`` when the
    detected theme name is invalid or missing.
    """
    if svgs:
        m = _DATA_THEME_RE.search(svgs[0])
        if m:
            theme_name = m.group(1)
            # Validate theme CSS file exists
            from app.services.ppt.theme_token_resolver import _THEMES_DIR
            if (_THEMES_DIR / f"{theme_name}.css").is_file():
                return theme_name
    return "apple"


def _write_svg_artifact_files(artifact_id: str, resolved_svgs: list[str], preview_html: str) -> None:
    """Write SVG source files and preview to data/ppt-output/ for debugging and manual editing."""
    from app.core.data_path import PPT_OUTPUT_DIR
    output_dir = PPT_OUTPUT_DIR / artifact_id
    output_dir.mkdir(parents=True, exist_ok=True)
    for i, svg in enumerate(resolved_svgs):
        (output_dir / f"source_slide_{i + 1}.svg").write_text(svg, encoding="utf-8")
    (output_dir / "preview.html").write_text(preview_html, encoding="utf-8")


class PptArtifactService:
    def __init__(self, session_factory=create_db_session) -> None:
        self.session_factory = session_factory
        self.model = PptArtifactModel
        self._last_quality_errors: list[str] = []
        self._last_quality_warnings: list[str] = []
        # 按 session 隔离的质量门结果（TECH-DEBT-2026-09：
        # 替代跨会话共享的 _last_quality_* 可变状态；旧属性保留供既有调用方/测试兼容）
        self._quality_feedback: dict[str, tuple[list[str], list[str]]] = {}

    def set_quality_feedback(self, session_id: str, errors: list[str], warnings: list[str]) -> None:
        """记录指定 session 最近一次质量门结果。"""
        self._quality_feedback[session_id] = (list(errors), list(warnings))

    def get_quality_feedback(self, session_id: str) -> tuple[list[str], list[str]]:
        """读取指定 session 最近一次质量门结果（无记录时返回空列表）。"""
        return self._quality_feedback.get(session_id, ([], []))

    async def create_from_slides_dir(
        self, session_id: str, slides_dir: Path,
    ) -> dict[str, Any] | None:
        """Read slide SVG files from a directory, validate, and create a PPT artifact."""
        import logging

        _logger = logging.getLogger("ppt_artifact.slides_dir")

        if not slides_dir.exists():
            _logger.debug(f"slides_dir does not exist: {slides_dir}")
            self._last_quality_errors = [f"幻灯片目录不存在: {slides_dir}"]
            self._last_quality_warnings = []
            self.set_quality_feedback(session_id, self._last_quality_errors, self._last_quality_warnings)
            return None

        svg_files = sorted(slides_dir.glob("slide_*.svg"), key=_slide_num_key)
        need = min_slides()
        if len(svg_files) < need:
            _logger.debug(f"Not enough slides: {len(svg_files)} < {need}")
            self._last_quality_errors = [f"幻灯片不足 {need} 页（当前 {len(svg_files)} 页）"]
            self._last_quality_warnings = []
            self.set_quality_feedback(session_id, self._last_quality_errors, self._last_quality_warnings)
            return None

        # 在线程池中执行同步的 SVG 处理，防止阻塞事件循环
        import asyncio
        process_result = await asyncio.to_thread(
            self._process_slides_sync, svg_files, _logger
        )
        if process_result is None:
            return None

        svgs, resolved_svgs, raw_svgs, theme_name, preview_html, quality_errors, quality_warnings = process_result
        self._last_quality_errors = quality_errors
        self._last_quality_warnings = quality_warnings
        self.set_quality_feedback(session_id, quality_errors, quality_warnings)
        # Structural quality failures (missing/mismatched viewBox, critical SVG errors)
        # hard-block artifact creation so broken decks are not persisted.
        if quality_errors:
            _logger.warning("PPT quality gate rejected slides: %s", quality_errors)
            return None

        artifact_id = uuid.uuid4().hex
        slide_count = len(resolved_svgs)

        title_match = re.search(r'<text[^>]*font-size="(?:68|72|56|60)"[^>]*>([^<]+)</text>', resolved_svgs[0])
        if not title_match:
            title_match = re.search(r'<text[^>]*font-weight="(?:800|700|bold)"[^>]*>([^<]+)</text>', resolved_svgs[0])
        title = title_match.group(1).strip() if title_match else "演示文稿"

        def _run():
            with self.session_factory() as db:
                db.add(
                    PptArtifactModel(
                        artifact_id=artifact_id,
                        session_id=session_id,
                        title=title,
                        slide_count=slide_count,
                        deck_json=dump_json({
                            "theme": theme_name,
                            "svgs": resolved_svgs,
                            "raw_svgs": raw_svgs,
                        }),
                        preview_html=preview_html,
                        metadata_json=dump_json({
                            "source": "svg-ppt",
                            "theme": theme_name,
                            "raw_chars": sum(len(s) for s in svgs),
                        }),
                    )
                )
                db.commit()
        await asyncio.to_thread(_run)

        _write_svg_artifact_files(artifact_id, resolved_svgs, preview_html)

        return {
            "artifact_id": artifact_id,
            "session_id": session_id,
            "title": title,
            "slide_count": slide_count,
            "html": preview_html,
            "theme": theme_name,
        }

    @staticmethod
    def _process_slides_sync(svg_files: list[Path], _logger) -> tuple | None:
        """同步处理 SVG 文件（在线程池中运行）"""
        from app.services.ppt.theme_token_resolver import load_theme_tokens, resolve_token_values

        svgs = []
        for f in svg_files:
            raw = f.read_text(encoding="utf-8", errors="replace").strip()
            if raw.startswith("<svg"):
                # 先做可无损修复的格式修正，再交给质量门。
                #
                # 关键：质量门（下方 checker.check_file）**重新读磁盘文件**，
                # 不读这个内存变量 —— 只改内存等于没改。而它把「Invalid XML」
                # 列为 critical error 直接拒绝建产物，属性值内嵌引号
                # （``font-family=''A','B'``）这种可确定性修复的格式问题
                # 就会让整份 PPT 生成失败 / 导出空白页。
                # 所以这里必须**写回磁盘**，让质量门看到修复后的内容。
                repaired = sanitize_svg_xml(raw)
                if repaired != raw:
                    f.write_text(repaired, encoding="utf-8")
                    _logger.info("sanitized SVG before quality gate: %s", f.name)
                svgs.append(repaired)
            else:
                _logger.warning(f"Slide file doesn't start with <svg>: {f}")

        # Run SVG quality check
        #
        # 判定策略（2026-12-04 修正，P0-10）：**默认阻断**，只对明确可降级的
        # 项放行。
        #
        # 此前是反过来的——用 `_CRITICAL_KEYWORDS` 子串白名单挑出 critical：
        #   ["forbidden element", "viewBox mismatch", "Invalid XML", "rgba()", ...]
        # 但 checker 的 forbidden 报错文案是
        #   "Detected forbidden <script> element (scripts and event handlers forbidden)"
        # 里没有字面量 "forbidden element"（中间隔着 `<script>`），
        # 于是 <script> / <style> / <foreignObject> / 事件属性**全部落进
        # all_warnings 并照常建产物** —— 质量门形同装饰，且与未净化的预览
        # 共同构成完整 XSS 链。
        #
        # 现在：凡 checker 判为 error 的一律阻断，只有这些"可接受噪声"降级：
        _DOWNGRADEABLE_ERROR_PATTERNS = (
            # 仅提示性的排版建议（不影响安全与渲染正确性）
            "font size",
            "text overflow",
        )
        quality_errors: list[str] = []
        quality_warnings: list[str] = []

        try:
            from app.services.ppt.svg_quality_checker import (
                SVGQualityChecker,
                check_spec_lock_consistency,
                check_layout_discipline,
            )
            checker = SVGQualityChecker()
            critical_errors: list[str] = []
            all_warnings: list[str] = []
            for f in svg_files:
                result = checker.check_file(str(f), "ppt169")
                for err in result.get("errors", []):
                    lowered = err.lower()
                    if any(pat in lowered for pat in _DOWNGRADEABLE_ERROR_PATTERNS):
                        all_warnings.append(f"{f.name}: {err}")
                    else:
                        # 默认阻断：安全检查失败必须拦住产物
                        critical_errors.append(f"{f.name}: {err}")
                for w in result.get("warnings", []):
                    all_warnings.append(f"{f.name}: {w}")

            for i, svg_content in enumerate(svgs):
                slide_name = f"slide_{i+1}.svg"
                spec_warnings = check_spec_lock_consistency(svg_content)
                layout_warnings = check_layout_discipline(svg_content)
                for w in spec_warnings + layout_warnings:
                    all_warnings.append(f"{slide_name}: {w}")

            try:
                from app.services.ppt.anti_slop_checker import check_anti_slop
                for i, svg_content in enumerate(svgs):
                    slide_name = f"slide_{i+1}.svg"
                    slop_findings = check_anti_slop(svg_content)
                    for f in slop_findings:
                        msg = f"{slide_name}: [{f.severity}] {f.code} — {f.message}"
                        # P1-16：anti-slop 的 P0 发现必须**阻断**，不能只记 warning。
                        # 此前一律进 all_warnings → 导出照常进行，anti_slop 成了
                        # "报告器"而不是"质量门"（`has_critical_slops()` 也因此
                        # 全仓零调用、形同死代码）。
                        # P0 的语义是"这页有必须修的设计硬伤"（如品牌色误用、
                        # 布局塌陷），放行等于把检查器的判断当建议。
                        if f.severity == "P0":
                            critical_errors.append(msg)
                        else:
                            all_warnings.append(msg)
            except Exception as exc:
                _logger.debug("Anti-slop check skipped: %s", exc)

            if critical_errors:
                _logger.warning(
                    "SVG quality check found %d critical errors (blocking artifact): %s",
                    len(critical_errors), critical_errors,
                )
                quality_errors = critical_errors
                quality_warnings = all_warnings[:10]
            else:
                quality_errors = []
                quality_warnings = all_warnings[:10]

            for w in all_warnings:
                _logger.info("Quality check: %s", w)
        except Exception as exc:
            _logger.warning("Quality check skipped (error initializing): %s", exc)

        if not validate_svg_slides(svgs):
            _logger.warning(f"validate_svg_slides failed: count={len(svgs)} (blocking artifact)")
            reasons = []
            need = min_slides()
            if len(svgs) < need:
                reasons.append(f"SVG 页数不足: {len(svgs)} < {need}")
            for i, svg in enumerate(svgs):
                if not _VIEWBOX_RE.search(svg):
                    reasons.append(f"slide_{i+1}.svg 缺少 viewBox 属性")
            if not reasons:
                reasons.append("所有幻灯片的 viewBox 不一致")
            quality_errors = reasons
            quality_warnings = []

        theme_name = _detect_theme_name_from_svg(svgs)
        tokens = load_theme_tokens(theme_name)

        raw_svgs = svgs.copy()
        resolved_svgs = [resolve_token_values(svg, tokens) for svg in svgs]

        try:
            from app.services.ppt.svg_finalize.svg_rect_to_path import process_svg as rect_to_path
            processed = []
            for svg in resolved_svgs:
                svg, _count = rect_to_path(svg)
                processed.append(svg)
            resolved_svgs = processed
        except Exception as exc:
            _logger.debug("rect-to-path post-processing skipped: %s", exc)

        resolved_svgs = [sanitize_svg_xml(svg) for svg in resolved_svgs]
        raw_svgs = [sanitize_svg_xml(svg) for svg in raw_svgs]

        preview_html = prepare_svg_preview(raw_svgs, theme_name)

        return svgs, resolved_svgs, raw_svgs, theme_name, preview_html, quality_errors, quality_warnings

    async def get_latest_for_session(self, session_id: str) -> dict[str, Any] | None:
        def _run():
            with self.session_factory() as db:
                from sqlalchemy import select, desc
                row = db.scalar(
                    select(PptArtifactModel)
                    .where(PptArtifactModel.session_id == session_id)
                    .order_by(desc(PptArtifactModel.created_at))
                    .limit(1)
                )
                if row is None:
                    return None
                return self._row_to_dict(row)
        return await asyncio.to_thread(_run)

    def _row_to_dict(self, row: PptArtifactModel) -> dict[str, Any]:
        return {
            "artifact_id": row.artifact_id,
            "session_id": row.session_id,
            "title": row.title,
            "slide_count": row.slide_count,
            "html": row.preview_html,
            "deck_json": row.deck_json,
            "metadata": load_json(row.metadata_json, {}),
        }

    async def get(self, artifact_id: str) -> dict[str, Any] | None:
        def _run():
            with self.session_factory() as db:
                row = db.get(PptArtifactModel, artifact_id)
                if row is None:
                    return None
                return self._row_to_dict(row)
        return await asyncio.to_thread(_run)

    async def list_for_session(self, session_id: str) -> list[dict[str, Any]]:
        """列出该会话的全部 PPT 版本（按时间倒序，最新在前）。

        每轮生成/迭代都会写入一条新 artifact，因此这张表天然就是版本历史。
        只返回轻量字段（不含 deck_json / preview_html，避免大字段传输）。
        """
        def _run():
            with self.session_factory() as db:
                from sqlalchemy import select, desc
                rows = db.scalars(
                    select(PptArtifactModel)
                    .where(PptArtifactModel.session_id == session_id)
                    .order_by(desc(PptArtifactModel.created_at))
                ).all()
                return [
                    {
                        "artifact_id": row.artifact_id,
                        "session_id": row.session_id,
                        "title": row.title,
                        "slide_count": row.slide_count,
                        "created_at": isoformat_app_timezone(row.created_at),
                    }
                    for row in rows
                ]
        return await asyncio.to_thread(_run)

    async def update_svgs(self, artifact_id: str, svgs: list[str], theme_name: str = "apple") -> bool:
        """Update SVG slides for an artifact and regenerate preview HTML."""
        def _run():
            with self.session_factory() as db:
                row = db.get(PptArtifactModel, artifact_id)
                if row is None:
                    return False

                deck = load_json(row.deck_json, {})
                deck["svgs"] = svgs
                # 更新预览 HTML
                preview_html = prepare_svg_preview(svgs, theme_name)
                row.deck_json = dump_json(deck)
                row.preview_html = preview_html
                row.slide_count = len(svgs)
                db.commit()
                return True
        return await asyncio.to_thread(_run)

    @staticmethod
    def extract_svgs_from_artifact(artifact: dict[str, Any]) -> list[str]:
        """Extract SVG page strings from an artifact's ``deck_json.svgs``."""
        deck = load_json(artifact.get("deck_json", "{}"), {})
        if isinstance(deck, dict) and "svgs" in deck:
            svgs = deck["svgs"]
            if isinstance(svgs, list) and svgs:
                return svgs
        return []

    async def retheme(self, artifact_id: str, new_theme: str) -> dict[str, Any] | None:
        """Switch theme for an existing artifact and regenerate preview HTML.

        Uses raw_svgs (with var(--token) references) if available, falls back to resolved svgs.
        Returns updated artifact dict or None if not found.
        """
        import logging
        from app.services.ppt.theme_token_resolver import (
            load_theme_tokens,
            resolve_token_values,
            list_available_themes,
        )

        _logger = logging.getLogger("ppt_artifact.retheme")

        # Validate theme exists
        available = list_available_themes()
        if new_theme not in available:
            _logger.warning("Theme '%s' not available. Available: %s", new_theme, available)
            return None

        def _run():
            with self.session_factory() as db:
                row = db.get(PptArtifactModel, artifact_id)
                if row is None:
                    return None

                deck = load_json(row.deck_json, {})

                # 优先使用原始 SVG（带 var(--token)），否则用已解析的
                raw_svgs = deck.get("raw_svgs", deck.get("svgs", []))
                if not raw_svgs:
                    _logger.warning("No SVGs found in artifact %s", artifact_id)
                    return None

                # 用新主题解析 token
                tokens = load_theme_tokens(new_theme)
                resolved_svgs = [resolve_token_values(svg, tokens) for svg in raw_svgs]

                # Post-processing
                try:
                    from app.services.ppt.svg_finalize.svg_rect_to_path import process_svg as rect_to_path
                    processed = []
                    for svg in resolved_svgs:
                        svg, _count = rect_to_path(svg)
                        processed.append(svg)
                    resolved_svgs = processed
                except Exception:
                    pass

                resolved_svgs = [sanitize_svg_xml(svg) for svg in resolved_svgs]

                # 生成新的预览 HTML
                preview_html = prepare_svg_preview(raw_svgs, new_theme)

                # 更新数据库
                deck["theme"] = new_theme
                deck["svgs"] = resolved_svgs
                # raw_svgs 保持不变

                row.deck_json = dump_json(deck)
                row.preview_html = preview_html

                metadata = load_json(row.metadata_json, {})
                metadata["theme"] = new_theme
                row.metadata_json = dump_json(metadata)

                db.commit()

                return {
                    "artifact_id": row.artifact_id,
                    "session_id": row.session_id,
                    "title": row.title,
                    "slide_count": row.slide_count,
                    "html": row.preview_html,
                    "theme": new_theme,
                }

        return await asyncio.to_thread(_run)
