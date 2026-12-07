"""ArtifactFactory：PPT / website / spreadsheet 工件创建与 PPTX 导出。

从原 ``app/services/agent_service.py`` 整段搬移（TECH-DEBT-2026-09 拆分）：
- _create_ppt_artifact / _create_website_artifact / _create_sheet_artifact
- _inline_dist_assets / _get_edit_hint / _infer_project_slug_from_tools
- _export_pptx_sync

本类为 Mixin：由 ``service.AgentService`` 组合继承，依赖宿主提供的属性
（self.ppt_artifacts: PptArtifactService）。
"""

import asyncio
import logging
from pathlib import Path
from typing import Any

from app.core.data_path import (
    DATA_DIR,
    DOCUMENTS_DIR,
    SHEETS_DIR,
    WEBSITES_DIR,
    _parse_dir_name,
)
from app.services.website_stack import detect_stack

_logger = logging.getLogger("agent")


# ── PPTX 导出辅助（P1-20）────────────────────────────────────────────────


def _normalize_svg_entities(svg: str) -> str:
    """把 HTML 命名实体换成数字实体，避免 XML 解析失败。

    `&nbsp;` / `&mdash;` 这类 HTML 实体在严格 XML 里是未定义实体，`ET.parse`
    会直接抛错。此前这步排在图片内联**之后** —— 于是含实体的页在图片内联那
    一步就解析失败、整页图片被跳过（用户看到"预览有图、导出没图"）。
    现在提前到所有后处理之前。
    """
    replacements = {
        "&nbsp;": "&#160;",
        "&copy;": "&#169;",
        "&reg;": "&#174;",
        "&trade;": "&#8482;",
        "&mdash;": "&#8212;",
        "&ndash;": "&#8211;",
        "&ldquo;": "&#8220;",
        "&rdquo;": "&#8221;",
        "&lsquo;": "&#8216;",
        "&rsquo;": "&#8217;",
        "&hellip;": "&#8230;",
        "&bull;": "&#8226;",
    }
    for src, dst in replacements.items():
        svg = svg.replace(src, dst)
    import re

    # 其余裸 `&`（非已有实体/数字引用）一律转义
    svg = re.sub(
        r"&(?!amp;|lt;|gt;|quot;|apos;|#\d+;|#x[0-9a-fA-F]+;)", "&amp;", svg
    )
    return svg.replace("<br>", "<br/>").replace("<hr>", "<hr/>")


def _artifact_source_dir(artifact_id: str) -> Path | None:
    """产物原始目录（PPT 的 source_slide_*.svg 与图片素材所在地）。"""
    try:
        from app.core.data_path import PPT_OUTPUT_DIR

        candidate = PPT_OUTPUT_DIR / artifact_id
        return candidate if candidate.is_dir() else None
    except Exception:  # noqa: BLE001 —— 定位失败只影响图片，不该挡住导出
        return None


def _resolve_relative_assets(svg: str, src_root: Path, tmpdir: Path) -> str:
    """把 SVG 里的相对图片路径重写成绝对路径。

    为什么需要（P1-20）：导出时 SVG 被写进一个全新的临时目录，而 SVG 里的
    `xlink:href="./assets/x.png"` 是相对**产物原始目录**的。在 tempdir 里
    这些路径解析不到 → 图片内联失败 → 导出后图片全丢。

    这里把相对路径改写成原始目录下的绝对路径，让内联逻辑能读到真实文件。
    已经是绝对路径 / data URI / http(s) 的一律不动。
    """
    import re

    def _fix(match: re.Match[str]) -> str:
        attr, quote, ref = match.group(1), match.group(2), match.group(3)
        lowered = ref.lower()
        if (
            not ref
            or lowered.startswith(("data:", "http://", "https://", "//"))
            or ref.startswith("/")
            or re.match(r"^[a-zA-Z]:[\\/]", ref)  # Windows 绝对路径
        ):
            return match.group(0)
        candidate = (src_root / ref.lstrip("./")).resolve()
        try:
            candidate.relative_to(src_root.resolve())
        except ValueError:
            # 越界（../ 逃逸）→ 保持原样，让后续逻辑按"找不到"处理
            return match.group(0)
        if not candidate.is_file():
            return match.group(0)
        return f"{attr}={quote}{candidate.as_posix()}{quote}"

    return re.sub(
        r'(xlink:href|href)\s*=\s*(["\'])([^"\']*)\2',
        _fix,
        svg,
    )


class ArtifactFactory:
    """PPT / website 工件工厂（Mixin，由 AgentService 组合继承）。

    依赖宿主（AgentService）提供的属性：
    - ``self.ppt_artifacts``: PptArtifactService
    """

    async def _create_ppt_artifact(self, session_id: str) -> dict[str, Any] | None:
        """Create a PPT artifact from saved slides in the session work directory."""
        from app.core.data_path import get_current_user_id, slides_dir

        # 目录由会话工作区确定性算出：<workspaces>/u<uid>/s<sid>/slides
        user_id = get_current_user_id() or 0
        _slides_dir = await asyncio.to_thread(
            slides_dir, user_id, session_id, create=True
        )
        try:
            artifact = await self.ppt_artifacts.create_from_slides_dir(session_id, _slides_dir)
            if artifact is not None:
                _logger.info("ppt artifact created: session=%s slides=%d", session_id, artifact.get("slide_count", 0))
            else:
                _logger.info("ppt artifact skipped: session=%s (no slides found)", session_id)
            return artifact
        except Exception as exc:
            _logger.exception("ppt artifact creation failed: session=%s", session_id)
            # 按 session 隔离记录质量门结果（原先写入跨会话共享的 _last_quality_* 属性）
            self.ppt_artifacts.set_quality_feedback(
                session_id, [f"artifact 创建异常: {type(exc).__name__}: {exc}"], []
            )
            return None

    @staticmethod
    def _infer_project_slug_from_tools(
        session_id: str | None = None, user_id: int | None = None
    ) -> str | None:
        """找出**本会话**最新一轮构建的网站项目目录。

        目录名 ``u<uid>_s<session>_v<version>`` 自带会话号：给定 session_id 时
        只在该会话的目录里挑**版本号最大**的一个 —— 项目目录是原地迭代的，
        同会话多轮生成后最新产物一定是版本号最大的那个，比 mtime 可靠
        （拷贝 / 同步 / 回滚都会打乱 mtime）。传入 user_id 时再把范围收窄到
        本人名下（目录号自带 uid，能挡住极端情况下的会话号撞车）。

        历史实现的坑（正是"预览里显示的不是我刚生成的网站，点刷新才对"的根因）：
        旧版**完全不看会话**，扫全库取「最近修改的 dist」。而 data/websites 是
        所有用户共用的 —— 别的会话、甚至别的用户刚构建完，SSE 的 artifact_ready
        就会把**那个**项目当成"本轮产物"推给前端；用户点「刷新」走的是
        ``get_latest_website_artifact``（它一直按会话过滤），于是又变回正确的。
        所以这里绝不能退回全局兜底：没有 session_id 就返回 None。
        """
        if not session_id:
            return None
        _websites_dir = WEBSITES_DIR
        if not _websites_dir.exists():
            return None

        best_ver = -1
        best_name: str | None = None
        for proj in _websites_dir.iterdir():
            if not proj.is_dir() or proj.name.startswith("."):
                continue
            parsed = _parse_dir_name(proj.name)
            if parsed is None or parsed[1] != session_id:
                continue
            if user_id is not None and parsed[0] != user_id:
                continue
            dist = proj / "dist"
            if dist.exists() and dist.is_dir():
                index_html = dist / "index.html"
                if index_html.exists() and parsed[2] > best_ver:
                    best_ver = parsed[2]
                    best_name = proj.name
        return best_name

    @staticmethod
    def _inline_dist_assets(dist_dir: "Path", html: str) -> str:
        """Inline CSS and JS assets from dist/ into a self-contained HTML document.

        Vite-built index.html references /assets/... paths which can't resolve
        inside an iframe srcdoc. This reads each local asset and inlines it.
        """
        import re as _re

        def _read_asset(href: str) -> str | None:
            path = href.lstrip("/")
            base = dist_dir.resolve()
            file_path = (base / path).resolve()
            if not file_path.is_relative_to(base) or not file_path.exists():
                return None
            try:
                return file_path.read_text(encoding="utf-8")
            except Exception as e:
                _logger.debug("File read failed: %s — %s", file_path, e)
                return None

        # Inline CSS: <link rel="stylesheet" href="/assets/xxx.css" /> → <style>
        link_re = _re.compile(
            r'<link\b[^>]*\brel\s*=\s*["\']stylesheet["\'][^>]*\bhref\s*=\s*["\']([^"\']+\.css)["\'][^>]*/?>',
            _re.IGNORECASE,
        )
        def _replace_link(match: _re.Match) -> str:
            href = match.group(1)
            content = _read_asset(href)
            if content is None:
                return match.group(0)
            return f"<style>{content}</style>"

        html = link_re.sub(_replace_link, html)

        # Inline JS: <script src="/assets/xxx.js"></script> → <script>...</script>
        script_re = _re.compile(
            r'<script\b([^>]*)\bsrc\s*=\s*["\']([^"\']+)["\']([^>]*)>\s*</script>',
            _re.IGNORECASE,
        )

        # 内联后必须剥掉的属性：
        # - ``type="module"``：Vite 产物是 IIFE 形式，不需要 module 语义；
        #   而 module script 在 srcdoc/blob iframe 里会走延迟执行与严格模式，
        #   一旦产物里含 import 或依赖 currentScript 就会整段不执行 ——
        #   实测表现就是「预览面板全白，但 dist 明明构建成功了」。
        # - ``crossorigin``：内联脚本没有跨域来源，保留它只会触发额外的
        #   安全检查（部分浏览器对内联 + crossorigin 组合直接拒绝执行）。
        _STRIP_ATTRS = _re.compile(
            r'\s+(?:type\s*=\s*["\']module["\']|crossorigin(?:=["\'](?:anonymous|use-credentials)["\'])?)',
            _re.IGNORECASE,
        )

        def _clean_attrs(attrs: str) -> str:
            """剥掉 type="module" / crossorigin，并压掉多余空白。"""
            cleaned = attrs
            for _ in range(4):  # 属性可能相邻出现，循环几轮直到稳定
                nxt = _STRIP_ATTRS.sub("", cleaned)
                if nxt == cleaned:
                    break
                cleaned = nxt
            return _re.sub(r'\s{2,}', ' ', cleaned).strip()

        def _replace_script(match: _re.Match) -> str:
            src = match.group(2)
            if src.startswith(("http://", "https://", "data:")):
                return match.group(0)
            content = _read_asset(src)
            if content is None:
                return match.group(0)
            before = _clean_attrs(match.group(1))
            after = _clean_attrs(match.group(3))
            prefix = f"<script {before}" if before else "<script"
            suffix = f" {after}>" if after else ">"
            return f"{prefix}{suffix}{content}</script>"

        html = script_re.sub(_replace_script, html)

        # 兜底：还留在文档里的 <script src=...>（内联失败的那些）改成
        # 绝对可解析的 blob 友好形式没有意义，直接提示不要依赖外部资源。
        return html

    async def _create_website_artifact(self, session_id: str) -> dict[str, Any] | None:
        """Create a website artifact from the built dist/ directory.

        项目目录由会话号推断（见 ``_infer_project_slug_from_tools``）——
        调用方无需也无法指定 slug，避免把别的会话/用户的项目当成"本轮产物"。
        """
        try:
            # slug 推断必须锚定本会话（见 _infer_project_slug_from_tools 的说明）：
            # 全库扫"最近修改的 dist"会把别的会话/用户的网站推给当前用户。
            # user_id 由 agent_service 在 run 开始时写入上下文（匿名渠道为 0，
            # 此时退回仅按会话过滤 —— 会话号本身全局唯一）。
            from app.core.data_path import get_current_user_id

            slug = await asyncio.to_thread(
                self._infer_project_slug_from_tools,
                session_id,
                get_current_user_id() or None,
            )
            if not slug:
                _logger.info("website artifact skipped: could not infer project slug")
                return None
            return await self.build_website_artifact(session_id, slug)
        except Exception:
            _logger.exception("website artifact creation failed: session=%s", session_id)
            return None

    # ── spreadsheet 工件 ───────────────────────────────────────────────

    async def _create_sheet_artifact(self, session_id: str) -> dict[str, Any] | None:
        """Create a spreadsheet artifact from the newest workbook snapshot on disk.

        与 website 同构：产物不是从模型输出里解析的，而是从 data/sheets 下
        build_sheet 写出的快照读回来的，所以刷新页面能重建、也不会出现
        "模型编了一个不存在的表格"。
        """
        try:

            def _find_latest() -> Path | None:
                if not SHEETS_DIR.exists():
                    return None
                best_ver = -1
                best: Path | None = None
                for child in SHEETS_DIR.iterdir():
                    if not child.is_dir() or not (child / "workbook.json").is_file():
                        continue
                    parsed = _parse_dir_name(child.name)
                    if parsed and str(parsed[1]) == session_id and parsed[2] > best_ver:
                        best_ver = parsed[2]
                        best = child
                return best

            directory = await asyncio.to_thread(_find_latest)
            if directory is None:
                return None
            return await self.build_sheet_artifact(session_id, directory)
        except Exception:
            _logger.exception("sheet artifact creation failed: session=%s", session_id)
            return None

    async def build_sheet_artifact(
        self, session_id: str, directory: Path
    ) -> dict[str, Any] | None:
        """从 data/sheets/{version_dir}/workbook.json 构建 spreadsheet 制品。"""
        from app.services.office.service import read_snapshot

        snapshot = await asyncio.to_thread(read_snapshot, directory)
        if not snapshot:
            _logger.info("sheet artifact skipped: unreadable snapshot at %s", directory)
            return None

        sheets = snapshot.get("sheets", {}) or {}
        order = snapshot.get("sheetOrder", []) or []
        sheet_names = [
            sheets[sid].get("name", sid) for sid in order if sid in sheets
        ]
        # 字段命名与 website 产物保持一致（type + snake_case），由前端翻译成
        # 前端的 Artifact 联合类型。
        return {
            "type": "spreadsheet",
            "artifact_id": directory.name,
            "session_id": session_id,
            "title": snapshot.get("name") or "未命名表格",
            "snapshot": snapshot,
            "sheet_names": sheet_names,
            "sheet_count": len(order),
        }

    async def get_latest_sheet_artifact(self, session_id: str) -> dict[str, Any] | None:
        """回源重建会话最新的表格制品（刷新页面后恢复预览面板用）。

        data/sheets 下目录形如 ``u{user}_s{session}_v{version}``，取版本号最大的一个。
        """
        return await self._create_sheet_artifact(session_id)

    # ── document 工件 ─────────────────────────────────────────────────

    async def _create_document_artifact(self, session_id: str) -> dict[str, Any] | None:
        """Create a document artifact from the newest IDocumentData snapshot.

        与 spreadsheet 同构：产物从 data/documents 下 build_document 写出的
        快照读回，刷新可重建，不依赖模型输出。
        """
        try:

            def _find_latest() -> Path | None:
                if not DOCUMENTS_DIR.exists():
                    return None
                best_ver = -1
                best: Path | None = None
                for child in DOCUMENTS_DIR.iterdir():
                    if not child.is_dir() or not (child / "document.json").is_file():
                        continue
                    parsed = _parse_dir_name(child.name)
                    if parsed and str(parsed[1]) == session_id and parsed[2] > best_ver:
                        best_ver = parsed[2]
                        best = child
                return best

            directory = await asyncio.to_thread(_find_latest)
            if directory is None:
                return None
            return await self.build_document_artifact(session_id, directory)
        except Exception:
            _logger.exception("document artifact creation failed: session=%s", session_id)
            return None

    async def build_document_artifact(
        self, session_id: str, directory: Path
    ) -> dict[str, Any] | None:
        """从 data/documents/{version_dir}/document.json 构建 document 制品。"""
        from app.services.office.document_service import read_snapshot

        snapshot = await asyncio.to_thread(read_snapshot, directory)
        if not snapshot:
            _logger.info("document artifact skipped: unreadable snapshot at %s", directory)
            return None
        body = snapshot.get("body") or {}
        # 段落符 \r 与收尾的 \n 都不是正文字数
        char_count = len((body.get("dataStream") or "").replace("\r", "").replace("\n", ""))
        return {
            # 字段命名与 website / spreadsheet 产物一致（type + snake_case）
            "type": "document",
            "artifact_id": directory.name,
            "session_id": session_id,
            "title": snapshot.get("title") or "未命名文档",
            "snapshot": snapshot,
            "char_count": char_count,
        }

    async def get_latest_document_artifact(self, session_id: str) -> dict[str, Any] | None:
        """回源重建会话最新的文档制品（刷新页面后恢复预览面板用）。"""
        return await self._create_document_artifact(session_id)

    async def get_latest_website_artifact(self, session_id: str) -> dict[str, Any] | None:
        """回源重建会话最新的网站制品（刷新页面后恢复预览面板用）。

        data/websites 下目录形如 ``u{user}_s{session}_v{version}``，取版本号最大的一个。
        """
        def _find_latest_slug() -> str | None:
            if not WEBSITES_DIR.exists():
                return None
            best_ver = -1
            best_name: str | None = None
            for child in WEBSITES_DIR.iterdir():
                if not child.is_dir():
                    continue
                parsed = _parse_dir_name(child.name)
                if parsed and str(parsed[1]) == session_id and parsed[2] > best_ver:
                    best_ver = parsed[2]
                    best_name = child.name
            return best_name

        try:
            slug = await asyncio.to_thread(_find_latest_slug)
            if not slug:
                return None
            return await self.build_website_artifact(session_id, slug)
        except Exception:
            _logger.exception("latest website artifact lookup failed: session=%s", session_id)
            return None

    async def build_website_artifact(self, session_id: str, slug: str) -> dict[str, Any] | None:
        """从 data/websites/{slug}/dist 构建 website 制品（预览 HTML 内联资源）。"""
        _websites_dir = WEBSITES_DIR
        project_dir = _websites_dir / slug
        dist_dir = project_dir / "dist"
        index_html = dist_dir / "index.html"
        if not index_html.exists():
            _logger.info("website artifact skipped: dist/index.html not found in %s", dist_dir)
            return None

        raw_html = await asyncio.to_thread(index_html.read_text, encoding="utf-8")
        preview_html = self._inline_dist_assets(dist_dir, raw_html)

        # Count files in dist and detect stack（同步 rglob 扫描放线程池）
        # 技术栈判定统一走 website_stack.detect_stack —— 以 package.json 的
        # dependencies 为准，只看后缀会把 .tsx 写的 React 判成 vanilla。
        def _scan_project():
            file_count = len([f for f in dist_dir.rglob("*") if f.is_file()])
            return file_count, detect_stack(project_dir)

        file_count, stack = await asyncio.to_thread(_scan_project)

        return {
            "type": "website",
            "artifact_id": session_id,  # use session_id as artifact_id for now
            "session_id": session_id,
            # 标题：slug 是机器标识（u<uid>_s<时间戳><随机>_v<n>），不能直接当标题
            # 显示。原来用 ``slug.replace("-", " ").title()``，Python 的 .title()
            # 会把每个词首字母大写 —— "u1_s1793675114671-xdt43g_v1" 变成
            # "U1_S1793675114671 Xdt43G_V1"，又长又丑还丢了原样。
            # 这里只把分隔符换成空格，保留原字符大小写；作品库那边的可读标题
            # 由会话标题派生，不依赖这里。
            "title": slug.replace("_", " ").replace("-", " "),
            "project_slug": slug,
            "stack": stack,
            "file_count": file_count,
            "preview_html": preview_html,
        }

    async def _get_edit_hint(self, session_id: str) -> str | None:
        """If the session has existing PPT artifacts, add an edit hint for save_slide."""
        try:
            artifact = await self.ppt_artifacts.get_latest_for_session(session_id)
            if artifact is None:
                return None
            title = artifact.get("title", "未命名")
            slide_count = artifact.get("slide_count", 0)
            # 目录由会话工作区确定性算出
            from app.core.data_path import get_current_user_id, slides_dir as _slides_dir_for

            slides_dir = _slides_dir_for(get_current_user_id() or 0, session_id)
            svg_files = sorted(slides_dir.glob("slide_*.svg"),
                                key=lambda p: int(p.stem.replace("slide_", ""))) if slides_dir.exists() else []
            file_list = "\n".join(
                f"  read_slide({f.stem.replace('slide_', '')})" for f in svg_files
            ) if svg_files else "  （无已保存文件）"
            from app.services.agent.prompts import PPT_EDIT_HINT_MARKER

            return (
                f"\n{PPT_EDIT_HINT_MARKER}\n"
                f"## 注意：当前对话已有 PPT「{title}」（{slide_count} 页）\n"
                f"用户可能要修改它。用 read_slide(N) 读取后，save_slide 覆盖修改的页：\n"
                f"{file_list}\n"
                f"如果是新建 PPT 要求，忽略此提示。\n"
                f"{PPT_EDIT_HINT_MARKER}"
            )
        except Exception:
            _logger.warning("_get_edit_hint failed for session=%s", session_id, exc_info=True)
            return None

    @staticmethod
    def _export_pptx_sync(
        artifact_id: str,
        svgs: list[str],
        canvas_format: str | None,
        use_native_shapes: bool,
        use_compat_mode: bool,
        transition: str | None,
        animation: str | None,
        enable_notes: bool,
    ) -> bytes:
        """同步执行 PPTX 导出（在线程池中运行）"""
        import logging
        import tempfile
        from pathlib import Path
        from app.services.ppt.svg_to_pptx import create_pptx_with_native_svg
        from app.services.ppt.svg_finalize.embed_icons import process_svg_file as _embed_icons
        from app.services.ppt.svg_finalize.align_embed_images import align_and_embed_images_in_svg as _align_images
        from app.services.ppt.svg_finalize.flatten_tspan import flatten_text_with_tspans as _flatten_tspan_text
        from app.services.ppt.svg_finalize.svg_rect_to_path import process_svg as _fix_rounded
        from app.services.ppt_artifact_service import sanitize_svg_xml
        from xml.etree import ElementTree as ET

        _logger = logging.getLogger("ppt_export")

        _logger.info(f"Exporting artifact {artifact_id}: {len(svgs)} slides, "
                     f"native_shapes={use_native_shapes}, compat={use_compat_mode}")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmpdir_path = Path(tmpdir)
            # P1-20：SVG 里的图片可能是**相对路径**（`./assets/x.png`、
            # `images/y.jpg`），它们相对的是产物原本所在的目录，而不是这个
            # 新建的临时目录。直接写进 tempdir 后图片必然找不到 →
            # 导出后图片全丢（用户在网页预览里能看到，导出却没有）。
            #
            # 修法：把产物目录作为 tempdir 的软链目标 —— 在 tempdir 里建一个
            # `__src__` 指向原目录，并把相对路径重写成 `__src__/...`。
            # 这样 svg_finalize 的图片内联逻辑能在 tempdir 内解析到真实文件。
            src_root = _artifact_source_dir(artifact_id)
            svg_paths: list[Path] = []
            for i, svg_content in enumerate(svgs):
                svg_path = tmpdir_path / f"slide{i + 1}.svg"
                svg_content = sanitize_svg_xml(svg_content)
                # 先做实体替换再交给图片内联（P1-20 第二点：此前实体修复
                # 排在 _align_images 之后，`&nbsp;` 会让 XML 解析失败、
                # 图片内联那一步直接跳过整页）。
                svg_content = _normalize_svg_entities(svg_content)
                if src_root is not None:
                    svg_content = _resolve_relative_assets(svg_content, src_root, tmpdir_path)
                svg_path.write_text(svg_content, encoding="utf-8")
                svg_paths.append(svg_path)

            # SVG post-processing
            _icons_dir = DATA_DIR / "icons"
            _processed = 0
            for svg_path in svg_paths:
                _processed += _embed_icons(svg_path, _icons_dir, dry_run=False, verbose=False)
                _processed += _align_images(svg_path, dry_run=False, verbose=False)[0]
                try:
                    svg_content = svg_path.read_text(encoding="utf-8")
                    # 属性值内的引号冲突（``font-family=''A','B'``）会让整页
                    # XML 非法、ET.parse 抛错后该页被 skip 成空白页。写入时
                    # sanitize 已修新数据，但存量产物在库里就是坏的形态 ——
                    # 导出时必须再兜一次（用户报"导出的 PPT 每一页都空白"）。
                    from app.services.ppt_artifact_service import (
                        _fix_attribute_quote_conflicts,
                    )

                    _repaired = _fix_attribute_quote_conflicts(svg_content)
                    if _repaired != svg_content:
                        _logger.info(
                            "repaired attribute quote conflicts in %s", svg_path.name
                        )
                        svg_content = _repaired
                        svg_path.write_text(svg_content, encoding="utf-8")
                    # 实体归一化已在写入 tempdir 前统一做过（_normalize_svg_entities），
                    # 这里不再重复替换。
                    svg_path.write_text(svg_content, encoding="utf-8")
                    import io
                    tree = ET.parse(io.StringIO(svg_content))
                    if _flatten_tspan_text(tree):
                        tree.write(str(svg_path), encoding="unicode", xml_declaration=False)
                        _processed += 1
                except Exception:
                    _logger.warning("tspan flatten failed for %s", svg_path.name, exc_info=True)
                try:
                    raw = svg_path.read_text(encoding="utf-8")
                    new_content, count = _fix_rounded(raw, verbose=False)
                    if count:
                        svg_path.write_text(new_content, encoding="utf-8")
                        _processed += count
                except Exception:
                    _logger.warning("rounded rect fix failed for %s", svg_path.name, exc_info=True)
            _logger.info(f"SVG post-processing: {_processed} changes across {len(svg_paths)} slides")

            output_path = tmpdir_path / "output.pptx"
            create_pptx_with_native_svg(
                svg_files=svg_paths,
                output_path=output_path,
                canvas_format=canvas_format or "ppt169",
                verbose=False,
                transition=transition or "fade",
                use_native_shapes=use_native_shapes,
                use_compat_mode=use_compat_mode,
                animation=animation or "mixed",
                enable_notes=enable_notes,
                notes={},
            )

            return output_path.read_bytes()
