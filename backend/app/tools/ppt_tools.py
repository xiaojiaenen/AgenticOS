"""PPT 生成工具 — save_slide 将 SVG 写入会话工作目录"""

import json
import os
from pathlib import Path

from app.services.agent.native.tool_registry import ToolRegistry

from app.core.data_path import (
    current_slides_dir,
    get_current_session_id,
)

# ---------------------------------------------------------------------------
# slides directory — uses versioned naming: u<user_id>_s<session_id>_v<N>
# ---------------------------------------------------------------------------
# session_id -> slides dir。按会话分键，避免跨用户串台。
_slides_dir_cache: dict[str, Path] = {}
# session_id -> 待消费的 slide plan / 设计参数摘要。
# 必须是**按会话分键的字典**，不能是全局单值 —— 全局单值时两个会话
# 同时生成 PPT，B 会话会读到 A 的计划与设计参数（串台）。
_pending_slide_plans: dict[str, list[dict]] = {}
_spec_lock_summaries: dict[str, str] = {}


def _current_ppt_sid() -> str:
    """当前会话 id（拿不到时退到 ``"default"``，保证单测可用）。"""
    return get_current_session_id() or "default"


_LAYOUT_NAMES_CACHE: set[str] | None = None


def _available_layout_names() -> set[str]:
    """磁盘上真实存在的 core-layout 模板名（不含扩展名）。

    为什么需要：`submit_slide_plan` 此前完全不校验 `layout` 字段，
    模型可以写任意名字。plan 里曾出现 17 个磁盘上不存在的 layout ——
    后续「读模板」必然失败，而错误只说"模板不存在"，模型不知道该用哪些。

    模板来自 ppt-template-library 技能的 references/core-layouts/。
    读不到（技能未装）时返回空集，调用方跳过校验（不因缺模板挡住生成）。
    """
    global _LAYOUT_NAMES_CACHE
    if _LAYOUT_NAMES_CACHE is not None:
        return _LAYOUT_NAMES_CACHE
    try:
        from app.core.data_path import DATA_DIR

        names: set[str] = set()
        # 优先运行时 DATA_DIR（部署时技能装在数据卷），回退仓库根
        # （测试环境会把 DATA_DIR 隔离到临时目录，那里没有技能库）。
        for root in (
            DATA_DIR / "skills" / "ppt-template-library" / "references" / "core-layouts",
            Path(__file__).resolve().parents[3]
            / "data"
            / "skills"
            / "ppt-template-library"
            / "references"
            / "core-layouts",
        ):
            if root.is_dir():
                found = {p.stem for p in root.glob("*.svg")}
                if found:
                    names = found
                    break
    except Exception:  # noqa: BLE001 —— 模板缺失不该挡住 plan 提交
        names = set()
    _LAYOUT_NAMES_CACHE = names
    return names


def reset_layout_names_cache() -> None:
    """清模板名缓存（测试 / 技能重装后调用）。"""
    global _LAYOUT_NAMES_CACHE
    _LAYOUT_NAMES_CACHE = None


def reset_slides_dir_cache(session_id: str | None = None) -> None:
    """清掉幻灯片目录缓存。

    传 ``session_id`` 只清该会话（推荐）；不传则全清（测试用）。
    注意：不重置 _pending_slide_plans 和 _spec_lock_summaries，它们需要跨
    stream 保持，防止上下文压缩后丢失计划和设计参数。
    """
    if session_id is None:
        _slides_dir_cache.clear()
    else:
        _slides_dir_cache.pop(session_id, None)


def pop_pending_slide_plan(session_id: str | None = None) -> list[dict] | None:
    """取走并清除 `submit_slide_plan` 提交的计划（按会话分键）。"""
    return _pending_slide_plans.pop(session_id or _current_ppt_sid(), None)


def _get_slides_dir() -> Path:
    """返回当前会话的幻灯片目录（``<workspace>/slides``）。

    缓存按 **session_id** 分键，而不是单个全局变量 —— 后者会让同一进程内
    不同会话互相污染：用户 A 建完 PPT 后，用户 B 的 save_slide 会写进
    A 的目录（这是修复前的真实缺陷，不是理论风险）。

    目录本身由 ``data_path.slides_dir()`` 确定性算出，不再需要「扫目录 +
    版本号递增」那套逻辑（那套的 _v1 后缀从来没被真正用到）。
    """
    session_id = get_current_session_id()
    if not session_id:
        raise RuntimeError("save_slide: session_id 未设置，无法确定写入目录")

    cached = _slides_dir_cache.get(session_id)
    if cached is not None and cached.exists():
        return cached

    slides_dir = current_slides_dir(create=True)
    if slides_dir is None:
        raise RuntimeError("save_slide: 无法解析会话工作区")
    _slides_dir_cache[session_id] = slides_dir
    return slides_dir


def _count_slides(slides_dir: Path) -> int:
    if not slides_dir.exists():
        return 0
    return len([f for f in slides_dir.iterdir() if f.suffix == ".svg"])


def _build_next_slide_hint(current_slide_num: int) -> str:
    """构建布局约束提示，注入到 save_slide 返回值中。

    硬约束格式：每页注入下一页的布局/标题/内容，禁止偏离。
    每 5 页注入完整剩余计划摘要。
    """
    _plan = _pending_slide_plans.get(_current_ppt_sid())
    if not _plan:
        return ""

    # 每 5 页注入完整剩余计划（防压缩丢失）
    if current_slide_num % 5 == 0:
        remaining = [s for s in _plan if s.get("slide_num", 0) > current_slide_num]
        if remaining:
            parts = [f"\n\n⚠️ 剩余计划约束（{len(remaining)} 页，必须严格遵守）："]
            for s in remaining:
                line = f"  P{s['slide_num']}: {s['layout']} — {s.get('title', '')}"
                if s.get("content"):
                    c = s["content"][:80] + ("..." if len(s["content"]) > 80 else "")
                    line += f"\n      内容: {c}"
                parts.append(line)
            parts.append("  → 禁止跳过、替换或合并页面布局。违反约束 = 任务失败。")
            return "\n".join(parts)

    # 每页注入下一页布局约束
    next_slide = next(
        (s for s in _plan if s.get("slide_num") == current_slide_num + 1),
        None,
    )
    if not next_slide:
        return ""

    parts = ["\n\n⚠️ 下一页生成约束（必须严格遵守）："]
    parts.append(f"  第{next_slide['slide_num']}页 layout: {next_slide['layout']}")
    if next_slide.get("title"):
        parts.append(f"  第{next_slide['slide_num']}页 title: {next_slide['title']}")
    if next_slide.get("content"):
        parts.append(f"  第{next_slide['slide_num']}页 content: {next_slide['content']}")
    parts.append(f"  → 禁止用其他布局替代。生成前必须先读取 {next_slide['layout']} 模板。")
    return "\n".join(parts)


def _build_batch_plan_hint(slides: list[dict]) -> str:
    """为批量保存构建本批次所有页的布局约束提示。"""
    _plan = _pending_slide_plans.get(_current_ppt_sid())
    if not _plan or not slides:
        return ""

    slide_nums = [s.get("slide_num", 0) for s in slides]
    planned = [s for s in _plan if s.get("slide_num") in slide_nums]
    if not planned:
        return ""

    parts = [f"\n\n⚠️ 本批次布局约束（{len(planned)} 页，必须严格遵守）："]
    for s in planned:
        line = f"  第{s['slide_num']}页: {s['layout']} — {s.get('title', '')}"
        if s.get("content"):
            c = s["content"][:60] + ("..." if len(s["content"]) > 60 else "")
            line += f" | {c}"
        parts.append(line)
    parts.append("  → 每页必须按指定布局生成，禁止替换。违反约束 = 任务失败。")
    return "\n".join(parts)


def _build_spec_lock_hint() -> str:
    """构建 spec_lock 摘要提示，注入到 save_slide 返回值中。"""
    _summary = _spec_lock_summaries.get(_current_ppt_sid(), "")
    if not _summary:
        return ""
    return f"\n\n🔒 设计参数：{_summary}"


# ---------------------------------------------------------------------------
# Tool registration
# ---------------------------------------------------------------------------
def register_ppt_tools(registry: ToolRegistry) -> None:

    @registry.tool(display_name="查图表模板")
    async def find_chart_template(query: str = "", template_key: str = "") -> str:
        """查询图表模板库（71 个可视化模板），决定该用哪种图表。

        两种用法：
        - 传 query（中文/英文意图，如「占比」「趋势」「流程」）→ 返回匹配的
          候选模板及各自的选型规则（Pick for … / Skip if …）；
        - 传 template_key → 返回该模板的完整 SVG 源码，照它的结构改数据。

        参数:
          query: 意图查询，如「占比」「趋势对比」「组织架构」
          template_key: 直接指定模板名（如 bar_chart、funnel_chart）
        """
        from app.services.ppt.chart_catalog import (
            catalog_size,
            get_chart_template,
            search_chart_templates,
        )

        if template_key:
            svg = get_chart_template(template_key)
            if svg is None:
                return f"模板 {template_key!r} 不存在。先不传 template_key 查一下可用模板。"
            return f"模板 {template_key} 的 SVG 源码（照此结构替换数据）：\n\n{svg}"

        results = search_chart_templates(query, limit=10)
        if not results:
            return (
                f"没有匹配「{query}」的模板（库内共 {catalog_size()} 个）。"
                "试试更通用的词，或不传 query 列出全部。"
            )
        lines = [f"匹配「{query or '全部'}」的图表模板（共 {catalog_size()} 个可选）：", ""]
        for r in results:
            lines.append(f"- **{r['key']}**：{r['summary']}")
        lines += ["", "选定后传 template_key 取它的 SVG 源码。"]
        return "\n".join(lines)

    @registry.tool(display_name="校验公式")
    async def validate_formula(latex: str) -> str:
        """校验 LaTeX 公式语法（本地 KaTeX）。写含公式的幻灯片前先校验，
        避免把解析不了的 LaTeX 直接渲染到页面上。

        参数:
          latex: 公式源码，如 \\frac{-b \\pm \\sqrt{b^2-4ac}}{2a}
        """
        import asyncio

        from app.services.ppt.latex_render import validate_latex

        # validate_latex 内部 spawn node 子进程（最长 30s），必须挪出事件循环
        # （横切 P0 9.1：async 路径同步阻塞会让所有并发请求排队）
        ok, err = await asyncio.to_thread(validate_latex, latex)
        if ok:
            return "公式语法正确，可直接使用。"
        return f"公式语法错误：{err}\n请修正后重试。"

    @registry.tool(display_name="测量文字")
    async def measure_text_fit(
        text: str,
        font_size: float,
        max_width: float,
        max_height: float = 0,
    ) -> str:
        """测量一段文字在给定宽度下是否放得下，并给出建议换行。

        SVG 的 <text> 不会自动换行，文字超宽会压到别的元素上。写页面之前
        用它自查：标题/正文在一个容器里会不会溢出。

        参数:
          text: 要测量的文字（可含换行）
          font_size: 字号（px，对应 SVG 的 font-size）
          max_width: 可用宽度（px）
          max_height: 可选，可用高度（px）；传 0 表示只判断宽度
        """
        from app.services.ppt.text_measure import fits, wrap_text

        ok, detail = fits(
            text,
            font_size,
            max_width,
            max_height if max_height > 0 else None,
        )
        lines = wrap_text(text, font_size, max_width)
        head = "放得下" if ok else "**放不下**"
        parts = [
            f"{head}：共 {detail['lines']} 行，最宽 {detail['widest']}px / 可用 {max_width}px"
            + (f"，高 {detail['height']}px / 可用 {max_height}px" if max_height > 0 else ""),
        ]
        if not ok:
            if detail["overflow_width"] > 0:
                parts.append(f"宽度超出 {detail['overflow_width']}px —— 建议缩短文字或调小字号")
            if detail["overflow_height"] > 0:
                parts.append(f"高度超出 {detail['overflow_height']}px —— 建议减少行数或调小字号")
        parts.append("")
        parts.append("建议换行：")
        for i, line in enumerate(lines, 1):
            parts.append(f"  {i}. {line}")
        return "\n".join(parts)

    @registry.tool(display_name="列出视觉风格")
    async def list_visual_styles(style_id: str = "") -> str:
        """查询 PPT 视觉风格（与配色主题正交的另一层）。

        不传参数返回全部 18 种风格的目录；传 style_id 返回该风格的完整规则
        （形状语言、字体特征、配色纪律、纹理层次）。

        视觉风格只管「怎么长」—— 形状、装饰密度、留白节奏、纹理；
        色值一律来自所选主题（var(--token)）。两者组合使用。

        参数:
          style_id: 可选，风格 id（如 swiss-minimal）；留空则列出全部
        """
        from app.services.ppt.visual_styles_data import (
            VISUAL_STYLES,
            list_styles,
            style_prompt_block,
        )

        if style_id:
            if style_id not in VISUAL_STYLES:
                known = ", ".join(sorted(VISUAL_STYLES))
                return f"未知风格 {style_id!r}。可用：{known}"
            return style_prompt_block(style_id)

        cat_names = {
            "corporate": "商务 / 产品",
            "editorial": "编辑 / 出版",
            "expressive": "表现 / 印刷",
            "hand_drawn": "手绘 / 笔刷",
            "specialty": "专门",
        }
        lines = [f"共 {len(VISUAL_STYLES)} 种视觉风格（与配色主题正交，色值来自主题）：", ""]
        current_cat = None
        for s in list_styles():
            if s["category"] != current_cat:
                current_cat = s["category"]
                lines.append(f"**{cat_names.get(current_cat, current_cat)}**")
            lines.append(f"- `{s['id']}` — {s['label']}：{s['summary'][:100]}")
        lines += ["", "调用 list_visual_styles(style_id='...') 查看某个风格的完整规则。"]
        return "\n".join(lines)

    @registry.tool(display_name="读取幻灯片")
    async def read_slide(slide_num: int) -> str:
        """读取已有幻灯片的 SVG 内容，用于修改前查看。

        参数:
          slide_num: 要读取的页码（从 1 开始）
        """
        slides_dir = _get_slides_dir()
        file_path = slides_dir / f"slide_{slide_num}.svg"
        if not file_path.exists():
            existing = _count_slides(slides_dir)
            return f"第 {slide_num} 页不存在（当前共 {existing} 页）"
        return file_path.read_text(encoding="utf-8")

    @registry.tool(display_name="保存幻灯片")
    async def save_slide(slide_num: int, svg: str, notes: str = "") -> str:
        """将一页 SVG 幻灯片写入会话工作目录。新建或覆盖已有页。每页调用一次，调用完所有页后停止即可。

        参数:
          slide_num: 页码（从 1 开始递增）
          svg: 完整的单个 <svg>...</svg> 元素，必须包含 viewBox="0 0 1280 720"
          notes: 演讲者备注（150-300字，口语化），可选
        """
        import re

        if not svg.strip().startswith("<svg"):
            return "错误：svg 参数必须以 <svg> 开头"
        if "viewBox" not in svg:
            return '错误：svg 必须包含 viewBox 属性，例如 viewBox="0 0 1280 720"'

        slides_dir = _get_slides_dir()
        file_path = slides_dir / f"slide_{slide_num}.svg"
        existed = file_path.exists()
        file_path.write_text(svg, encoding="utf-8")
        count = _count_slides(slides_dir)
        action = "已更新" if existed else "已保存"
        result = f"第 {slide_num} 页{action}（共 {count} 页）"

        # 保存演讲者备注
        if notes:
            notes_file = slides_dir / f"slide_{slide_num}.notes.md"
            notes_file.write_text(notes.strip(), encoding="utf-8")
            result += "\n📝 演讲者备注已保存"
        else:
            # 尝试从 SVG 注释中提取备注
            notes_match = re.search(r'<!--\s*notes:\s*(.*?)\s*-->', svg, re.DOTALL)
            if notes_match:
                extracted_notes = notes_match.group(1).strip()
                if extracted_notes:
                    notes_file = slides_dir / f"slide_{slide_num}.notes.md"
                    notes_file.write_text(extracted_notes, encoding="utf-8")
                    result += "\n📝 演讲者备注已从 SVG 注释中提取"

        # 自动保存检查点（用于分段执行）
        try:
            from app.services.ppt.resume_service import get_resume_service
            from app.services.agent_service import _current_session_id

            session_id = _current_session_id.get()
            _plan = _pending_slide_plans.get(session_id or _current_ppt_sid())
            if session_id and _plan:
                resume_service = get_resume_service()
                # 获取已完成的页码列表
                completed = []
                for f in slides_dir.glob("slide_*.svg"):
                    match = re.search(r'slide_(\d+)', f.name)
                    if match:
                        completed.append(int(match.group(1)))

                resume_service.save_checkpoint(
                    session_id=session_id,
                    slide_num=slide_num,
                    spec_lock=_spec_lock_summaries.get(session_id, ""),
                    slide_plan=_plan,
                    completed_slides=sorted(completed),
                )
        except Exception:
            # 检查点保存失败不影响主流程
            pass

        # 注入下一页计划提示（防上下文压缩丢失）
        result += _build_next_slide_hint(slide_num)

        # 注入 spec_lock 摘要（每页都注入，防压缩丢失）
        result += _build_spec_lock_hint()

        # 附带 SVG 预览（前端可提取渲染缩略图）
        result += f"\n<svg_preview>{svg}</svg_preview>"

        return result

    @registry.tool(display_name="批量保存幻灯片")
    async def save_slides_batch(slides_json: str) -> str:
        """批量保存多页幻灯片，减少 LLM 调用次数（推荐每 3 页一批）。

        参数:
          slides_json: JSON 数组字符串，每个元素包含:
            - slide_num(int): 页码（从 1 开始递增）
            - svg(str): 完整的 <svg>...</svg> 元素
            - notes(str,可选): 演讲者备注（150-300字，口语化）
          示例: '[{"slide_num":1,"svg":"<svg>...</svg>","notes":"备注"},...]'

        使用场景：一次生成 3 页幻灯片，减少 LLM 调用次数 40-60%。
        """
        import re

        try:
            slides = json.loads(slides_json)
            if not isinstance(slides, list):
                return "错误：slides_json 必须是 JSON 数组"
        except json.JSONDecodeError as e:
            return f"错误：JSON 解析失败 — {e}"

        slides_dir = _get_slides_dir()
        results = []

        for slide in slides:
            slide_num = slide.get("slide_num")
            svg = slide.get("svg", "")
            notes = slide.get("notes", "")

            if not slide_num:
                results.append("❌ 缺少 slide_num")
                continue

            if not svg.strip().startswith("<svg"):
                results.append(f"❌ 第 {slide_num} 页：svg 必须以 <svg> 开头")
                continue

            if "viewBox" not in svg:
                results.append(f"❌ 第 {slide_num} 页：svg 必须包含 viewBox 属性")
                continue

            file_path = slides_dir / f"slide_{slide_num}.svg"
            existed = file_path.exists()
            file_path.write_text(svg, encoding="utf-8")

            action = "已更新" if existed else "已保存"
            results.append(f"✅ 第 {slide_num} 页{action}")

            # 保存演讲者备注
            if notes:
                notes_file = slides_dir / f"slide_{slide_num}.notes.md"
                notes_file.write_text(notes.strip(), encoding="utf-8")
            else:
                # 尝试从 SVG 注释中提取备注
                notes_match = re.search(r'<!--\s*notes:\s*(.*?)\s*-->', svg, re.DOTALL)
                if notes_match:
                    extracted_notes = notes_match.group(1).strip()
                    if extracted_notes:
                        notes_file = slides_dir / f"slide_{slide_num}.notes.md"
                        notes_file.write_text(extracted_notes, encoding="utf-8")

        count = _count_slides(slides_dir)
        summary = "\n".join(results)

        # 注入本批次布局约束
        batch_hint = _build_batch_plan_hint(slides)

        # 注入 spec_lock 摘要
        spec_hint = _build_spec_lock_hint()

        # 注入下一页计划提示（取最后一页的 slide_num）
        last_slide_num = max((s.get("slide_num", 0) for s in slides), default=0)
        plan_hint = _build_next_slide_hint(last_slide_num)

        # 为每页附带 SVG 预览（前端可提取渲染缩略图）
        svg_previews = ""
        for slide in slides:
            svg = slide.get("svg", "")
            sn = slide.get("slide_num", 0)
            if svg and sn:
                svg_previews += f"\n<svg_preview>{svg}</svg_preview>"

        return f"批量保存完成（共 {count} 页）：\n{summary}{batch_hint}{spec_hint}{plan_hint}{svg_previews}"

    @registry.tool(display_name="批量编辑幻灯片")
    async def batch_edit_slides(operations_json: str) -> str:
        """批量编辑已保存的幻灯片，无需重新生成。支持文本替换、页码更新、删除、重排等操作。

        参数:
          operations_json: JSON 数组，每个元素是一个操作:
            - {"action":"replace_text","slides":[1,2,3],"find":"旧文本","replace":"新文本"}
            - {"action":"update_page_num","total":12} — 更新所有页的 X/12 页码
            - {"action":"delete","slides":[5]} — 删除指定页，后续页码前移
            - {"action":"swap","from":3,"to":7} — 交换两页
            - {"action":"reorder","new_order":[1,2,3,4,5]} — 按新顺序重排
        """
        import re
        import json

        try:
            operations = json.loads(operations_json)
            if not isinstance(operations, list):
                return "错误：operations_json 必须是 JSON 数组"
        except json.JSONDecodeError as e:
            return f"错误：JSON 解析失败 — {e}"

        slides_dir = _get_slides_dir()
        results = []

        def read_svg(num: int) -> str | None:
            p = slides_dir / f"slide_{num}.svg"
            return p.read_text(encoding="utf-8") if p.exists() else None

        def write_svg(num: int, content: str):
            (slides_dir / f"slide_{num}.svg").write_text(content, encoding="utf-8")

        def read_notes(num: int) -> str | None:
            p = slides_dir / f"slide_{num}.notes.md"
            return p.read_text(encoding="utf-8") if p.exists() else None

        def write_notes(num: int, content: str):
            (slides_dir / f"slide_{num}.notes.md").write_text(content, encoding="utf-8")

        def delete_files(num: int):
            svg_p = slides_dir / f"slide_{num}.svg"
            notes_p = slides_dir / f"slide_{num}.notes.md"
            if svg_p.exists(): svg_p.unlink()
            if notes_p.exists(): notes_p.unlink()

        for op in operations:
            action = op.get("action")

            if action == "replace_text":
                target_slides = op.get("slides", [])
                find_str = op.get("find", "")
                replace_str = op.get("replace", "")
                if not find_str:
                    results.append("❌ replace_text: 缺少 find 参数"); continue
                count = 0
                for sn in target_slides:
                    svg = read_svg(sn)
                    if svg and find_str in svg:
                        write_svg(sn, svg.replace(find_str, replace_str))
                        count += 1
                results.append(f"✅ replace_text: {count}/{len(target_slides)} 页已替换 '{find_str}' → '{replace_str}'")

            elif action == "update_page_num":
                total = op.get("total")
                if not total:
                    results.append("❌ update_page_num: 缺少 total 参数"); continue
                count = 0
                # P1-18：只替换**页码位置**的 N/M，不能全局 `\d+\s*/\s*\d+`。
                # 旧写法会把页面上任何 "2024/12"（日期）、"3/4"（比例）、
                # "TCP/IP 1/2" 之类一起改掉 —— 一份含日期的封面会被写成
                # "1 / 12" 的荒谬内容。
                #
                # 约束：数字位数 ≤3 且 cur ≤ tot，并加前后边界排除小数/长数字。
                # 无法区分的歧义（`3/4` 既可能是页码也可能是比例）保留原样不动
                # —— 宁可漏改，不可误改。
                def _replace_page_num(match: re.Match[str]) -> str:
                    cur, tot = int(match.group(1)), int(match.group(2))
                    if cur <= 999 and tot <= 999 and cur <= tot:
                        return f'{num} / {total}'
                    return match.group(0)

                for svg_file in sorted(slides_dir.glob("slide_*.svg")):
                    m = re.search(r'slide_(\d+)', svg_file.name)
                    if not m: continue
                    num = int(m.group(1))
                    svg = svg_file.read_text(encoding="utf-8")
                    # 页码形如 "3 / 12"：数字位数受限，排除日期/比例误伤
                    new_svg = re.sub(r'(?<![\d.])(\d{1,3})\s*/\s*(\d{1,3})(?![\d.])', _replace_page_num, svg)
                    # Replace "第X页" patterns
                    new_svg = re.sub(r'第\d+页', f'第{num}页', new_svg)
                    if new_svg != svg:
                        svg_file.write_text(new_svg, encoding="utf-8")
                        count += 1
                results.append(f"✅ update_page_num: {count} 页页码已更新为 /{total}")

            elif action == "delete":
                target_slides = sorted(op.get("slides", []), reverse=True)
                for sn in target_slides:
                    delete_files(sn)
                # Renumber remaining slides
                remaining = sorted(int(re.search(r'slide_(\d+)', f.name).group(1)) for f in slides_dir.glob("slide_*.svg") if re.search(r'slide_(\d+)', f.name))
                for i, old_num in enumerate(remaining, 1):
                    if i != old_num:
                        (slides_dir / f"slide_{old_num}.svg").rename(slides_dir / f"slide_{i}.svg")
                        notes_old = slides_dir / f"slide_{old_num}.notes.md"
                        if notes_old.exists():
                            notes_old.rename(slides_dir / f"slide_{i}.notes.md")
                results.append(f"✅ delete: 已删除 {len(target_slides)} 页，剩余 {len(remaining) - len(target_slides)} 页已重排")

            elif action == "swap":
                fr, to = op.get("from"), op.get("to")
                if not fr or not to:
                    results.append("❌ swap: 缺少 from/to 参数"); continue
                svg_fr, svg_to = read_svg(fr), read_svg(to)
                notes_fr, notes_to = read_notes(fr), read_notes(to)
                if svg_fr and svg_to:
                    write_svg(fr, svg_to); write_svg(to, svg_fr)
                    if notes_fr: write_notes(to, notes_fr)
                    if notes_to: write_notes(fr, notes_to)
                    results.append(f"✅ swap: 第{fr}页 ↔ 第{to}页")
                else:
                    results.append("❌ swap: 页面不存在")

            elif action == "reorder":
                new_order = op.get("new_order", [])
                if not new_order:
                    results.append("❌ reorder: 缺少 new_order 参数"); continue
                # P1-19：`new_order` 必须覆盖**全部**现有页，否则下面「先删光
                # 再按 new_order 写回」会把未列出的页静默丢掉（数据丢失）。
                existing_nums = sorted(
                    int(m.group(1))
                    for f in slides_dir.glob("slide_*.svg")
                    if (m := re.search(r'slide_(\d+)', f.name))
                )
                requested = [int(x) for x in new_order if str(x).isdigit()]
                missing = [n for n in existing_nums if n not in requested]
                duplicates = sorted({n for n in requested if requested.count(n) > 1})
                if duplicates:
                    results.append(
                        f"❌ reorder: new_order 含重复页号 {duplicates}，已跳过（不执行删除）"
                    )
                    continue
                if missing:
                    results.append(
                        f"❌ reorder: new_order 未覆盖全部页面（缺少 {missing}，"
                        f"现有 {existing_nums}）。为避免丢页已跳过；"
                        f"请提供完整排列（可包含所有页号，任意顺序）"
                    )
                    continue
                if set(requested) - set(existing_nums):
                    results.append(
                        f"❌ reorder: new_order 引用了不存在的页 "
                        f"{sorted(set(requested) - set(existing_nums))}"
                    )
                    continue
                # Read all current slides
                temp = {}
                for sn in new_order:
                    svg = read_svg(sn)
                    notes = read_notes(sn)
                    if svg: temp[sn] = {"svg": svg, "notes": notes}
                # 再保险：读到的页数必须与现有页数一致，否则不动盘
                if len(temp) != len(existing_nums):
                    results.append(
                        f"❌ reorder: 只读到 {len(temp)}/{len(existing_nums)} 页，已跳过（不执行删除）"
                    )
                    continue
                # Delete all
                for f in slides_dir.glob("slide_*"): f.unlink()
                # Write in new order
                for i, sn in enumerate(new_order, 1):
                    if sn in temp:
                        write_svg(i, temp[sn]["svg"])
                        if temp[sn]["notes"]: write_notes(i, temp[sn]["notes"])
                results.append(f"✅ reorder: {len(new_order)} 页已按新顺序重排")

        count = _count_slides(slides_dir)
        return f"批量编辑完成（共 {count} 页）：\n" + "\n".join(results)

    @registry.tool(display_name="读取演讲者备注")
    async def read_notes(slide_num: int) -> str:
        """读取指定幻灯片的演讲者备注。

        参数:
          slide_num: 要读取备注的页码（从 1 开始）
        """
        slides_dir = _get_slides_dir()
        notes_file = slides_dir / f"slide_{slide_num}.notes.md"

        if not notes_file.exists():
            # 尝试从 SVG 注释中提取
            svg_file = slides_dir / f"slide_{slide_num}.svg"
            if svg_file.exists():
                import re
                svg_content = svg_file.read_text(encoding="utf-8")
                notes_match = re.search(r'<!--\s*notes:\s*(.*?)\s*-->', svg_content, re.DOTALL)
                if notes_match:
                    return f"第 {slide_num} 页备注（从 SVG 注释提取）：\n\n{notes_match.group(1).strip()}"
            return f"第 {slide_num} 页没有演讲者备注"

        return f"第 {slide_num} 页备注：\n\n{notes_file.read_text(encoding='utf-8')}"

    @registry.tool(display_name="提交设计参数")
    async def submit_spec_lock(colors: str, fonts: str, icon_library: str, style: str = "") -> str:
        """【必须调用】提交 spec_lock 的核心设计参数。不调用此工具 = 任务失败。

        在输出 spec_lock 表格后，必须立即调用此工具持久化参数。
        不调用则后续页面生成时设计参数会丢失，导致风格不一致。

        参数:
          colors: 颜色方案摘要，如 "bg:#ffffff, primary:#1a1a2e, accent:#e94560, text:#333"
          fonts: 字体方案摘要，如 "title:Playfair Display 48px bold, body:Inter 16px"
          icon_library: 图标库名，如 "chunk-filled" 或 "tabler-outline"
          style: 设计风格名，如 "瑞士国际"、"编辑墨水"、"现代极简" 等（从秒数轮盘选定的风格）
        """
        _sid = _current_ppt_sid()
        style_part = f" | 风格:{style}" if style else ""
        _spec_lock_summaries[_sid] = (
            f"颜色:{colors} | 字体:{fonts} | 图标:{icon_library}{style_part}"
        )
        return f"设计参数已锁定：{_spec_lock_summaries[_sid]}"

    @registry.tool(display_name="提交幻灯片计划")
    async def submit_slide_plan(slides: str) -> str:
        """【必须调用】提交结构化的页面计划（JSON 数组），触发用户确认面板。不调用此工具 = 任务失败。

        在调用 submit_spec_lock 之后，必须立即调用此工具提交完整计划。
        计划包含每页的布局、标题和从文档提取的具体内容。不提交计划则无法开始生成。

        参数:
          slides: JSON 数组字符串，每个元素必须包含:
            - slide_num(int): 页码
            - layout(str): 布局类型
            - title(str): 页面标题
            - content(str): 该页需要展示的具体内容/数据（从参考文档提取，不可编造）
            - notes(str,可选): 备注
          示例: '[{"slide_num":1,"layout":"cover","title":"AI科普","content":"封面标题: AI科普 | 副标题: 入门指南","notes":"封面"}]'

        调用时机：spec_lock 输出、调用 submit_spec_lock 之后。工具会自动弹出决策面板等待用户确认。
        """
        import json
        import logging

        _logger = logging.getLogger("ppt_tools.submit_slide_plan")

        try:
            plan = json.loads(slides)
            if not isinstance(plan, list):
                return "错误：slides 必须是 JSON 数组"
            # layout 白名单（2026-12-04）：必须在磁盘模板里真实存在。
            # 此前完全不校验 —— plan 里的 layout 名在磁盘上并不存在，
            # 模型照着写、后续读模板必然失败，而错误信息只说"模板不存在"，
            # 模型不知道该用哪些名字。
            allowed_layouts = _available_layout_names()
            for item in plan:
                if not isinstance(item, dict) or "slide_num" not in item or "layout" not in item:
                    return "错误：每个元素必须包含 slide_num 和 layout 字段"
                layout_name = str(item.get("layout") or "").strip()
                if allowed_layouts and layout_name not in allowed_layouts:
                    return (
                        f"错误：第 {item.get('slide_num')} 页的 layout「{layout_name}」不存在。\n"
                        f"可用的 layout（{len(allowed_layouts)} 个）："
                        f"{', '.join(sorted(allowed_layouts))}\n"
                        "请从中选一个语义最接近的，不要自造名字。"
                    )
                if "content" not in item:
                    return (
                        "错误：每个元素必须包含 content 字段（从参考文档提取的具体数据）。\n"
                        "示例: {\"slide_num\":2, \"layout\":\"bullets\", \"title\":\"市场背景\", "
                        "\"content\":\"• 全球AI市场规模5500亿\\n• 年增长率42%\"}\n"
                        "如果没有参考文档，content 可以是该页要展示的核心信息摘要。"
                    )
        except json.JSONDecodeError as e:
            return f"错误：JSON 解析失败 — {e}"

        # 按会话持久化到模块级缓存（不跨会话串台，也不被
        # reset_slides_dir_cache 重置）
        _pending_slide_plans[_current_ppt_sid()] = plan

        # 构建完整的计划展示（含布局、标题、内容）
        plan_lines = []
        for s in plan:
            plan_lines.append(f"第{s['slide_num']}页 [{s['layout']}] {s.get('title', '')}")
            if s.get("content"):
                plan_lines.append(f"  内容: {s['content']}")
            plan_lines.append("")
        summary = "\n".join(plan_lines).strip()

        # 结构化计划（§8.15）：前端据此渲染成**计划卡片**（页面列表 +
        # 布局标签），而不是把 summary 当大段纯文本塞进 <pre>。
        #
        # 为什么同时保留 summary：`context` 是既有字段，前端旧版本/其它
        # 消费方（如日志、审计）依赖它；`plan` 是新增的可选字段，
        # 前端拿不到时回退纯文本，不会破。
        structured_plan = [
            {
                "slide_num": s.get("slide_num"),
                "layout": s.get("layout"),
                "title": s.get("title") or "",
                "content": s.get("content") or "",
            }
            for s in plan
        ]

        # 自动调用 ask_user_decision 等待用户确认
        try:
            from app.tools.decision_tools import request_decision
            from app.services.agent_service import _current_session_id

            session_id = _current_session_id.get() or "default"

            # 构建决策事件
            decision_event = {
                "type": "user_decision",
                "question": f"已规划 {len(plan)} 页幻灯片，确认开始生成？",
                "options": ["确认开始生成", "修改方案"],
                "context": summary,
                "plan": structured_plan,
                "kind": "ppt_slide_plan",
                "allow_custom": False,
            }

            _logger.info("PPT slide plan submitted: waiting for user confirmation")

            decision_id, answer = await request_decision(session_id, decision_event)

            if answer is None:
                _logger.warning("PPT decision timeout: %s", decision_id)
                return (
                    f"已提交 {len(plan)} 页计划，但用户未在规定时间内确认。\n"
                    f"页面列表：\n{summary}\n"
                    f"请等待用户回复。"
                )
            _logger.info("PPT decision resolved: %s → %s", decision_id, answer)
            if "确认" in answer or "开始生成" in answer:
                return (
                    f"已提交 {len(plan)} 页计划，用户已确认。\n"
                    f"页面列表：\n{summary}\n"
                    f"开始生成幻灯片。"
                )
            return (
                f"已提交 {len(plan)} 页计划，用户要求修改。\n"
                f"页面列表：\n{summary}\n"
                f"请根据用户反馈调整方案。"
            )

        except Exception as exc:
            _logger.warning("Failed to trigger decision panel: %s", exc)
            # 降级：返回普通确认提示
            return (
                f"已提交 {len(plan)} 页计划：\n{summary}\n"
                f'请回复"确认"开始生成，或提出修改意见。'
            )

    @registry.tool(display_name="继续生成PPT")
    async def resume_ppt(from_slide: int = 0) -> str:
        """从上次中断的地方继续生成 PPT。

        参数:
            from_slide: 从第几页开始（0=自动检测下一个未完成的页）

        返回: 恢复状态信息，包括 spec_lock 和剩余页面计划
        """
        from app.services.ppt.resume_service import get_resume_service
        from app.services.agent_service import _current_session_id

        session_id = _current_session_id.get() or "default"
        resume_service = get_resume_service()

        checkpoint = resume_service.load_checkpoint(session_id)
        if not checkpoint:
            return "未找到检查点，请开始新的 PPT 生成任务。"

        if from_slide == 0:
            # 自动找到下一个未完成的页
            next_slide = resume_service.get_next_slide(session_id)
            if next_slide is None:
                return "所有页面已生成完成！"
            from_slide = next_slide

        # 恢复 spec_lock
        _sid = _current_ppt_sid()
        _spec_lock_summaries[_sid] = checkpoint.spec_lock or ""

        # 恢复 slide_plan
        if checkpoint.slide_plan:
            _pending_slide_plans[_sid] = checkpoint.slide_plan

        hint = resume_service.get_resume_hint(session_id)

        return f"""已恢复检查点！

{hint}

从第 {from_slide} 页开始继续生成。
spec_lock 已恢复：{checkpoint.spec_lock}

请调用 save_slide 逐页生成剩余页面。"""

    @registry.tool(display_name="查看生成进度")
    async def check_ppt_progress() -> str:
        """查看当前 PPT 生成进度。

        返回: 已完成页数、剩余页数、检查点状态
        """
        from app.services.ppt.resume_service import get_resume_service
        from app.services.agent_service import _current_session_id

        session_id = _current_session_id.get() or "default"
        resume_service = get_resume_service()

        checkpoint = resume_service.load_checkpoint(session_id)
        if not checkpoint:
            return "未找到检查点，请开始新的 PPT 生成任务。"

        completed = checkpoint.completed_slides
        total = len(checkpoint.slide_plan)
        remaining = [
            s for s in checkpoint.slide_plan
            if s.get("slide_num") not in completed
        ]

        lines = [
            "**PPT 生成进度**",
            "",
            f"总页数: {total}",
            f"已完成: {len(completed)} 页",
            f"剩余: {len(remaining)} 页",
            "",
            f"**已完成页面**: {', '.join(f'第{n}页' for n in sorted(completed))}",
        ]

        if remaining:
            lines.append("")
            lines.append("**剩余页面**:")
            for s in remaining:
                lines.append(f"  - 第{s['slide_num']}页: {s.get('layout', 'unknown')} - {s.get('title', '无标题')}")

        return "\n".join(lines)

    if "save_slide" in os.environ.get("PPT_TOOLS_DISABLED", "").split(","):
        del registry._tools["save_slide"]
