"""PPT / website 模式的 prompt 目录注入文案与主题清单逻辑。

大段 prompt 文案（主题清单、快速决策表、网站工作流说明等）存放于
``app/resources/prompt_catalogs/`` 下的 md 文件，本模块用
``importlib.resources.files`` 读取（打包场景安全）。
文案内容自原 agent_service.py 原样搬运，仅将动态值改为 format 占位符。
"""

import asyncio
import datetime
import importlib.resources

from app.core.data_path import DESIGN_THEMES_DIR, WEBSITE_TEMPLATES_DIR
from app.services.ppt.theme_token_resolver import build_token_quick_ref, list_available_themes

_CATALOG_PACKAGE = "app.resources.prompt_catalogs"

# 注入段的边界标记（不可见字符序列，不会出现在正常文本里）。
# 用途：区分「用户说的话」与「系统塞给模型的目录文档」，
# 落库/回显前据此剥离，避免用户刷新后看到自己"发了一大段资源速查"。
WEBSITE_CATALOG_MARKER = "\n\u2063[[WEBSITE_CATALOG]]\u2063\n"

# PPT 模式注入（design_catalog）的边界标记。此前 design_catalog 是
# ``message + catalog`` 裸拼接、没有 marker —— strip_injected_catalog 只认
# website 的边界，PPT 用户消息里的「222 主题 + 工作流顺序 + CURRENT TIME」
# 全部落库回显，用户看到自己"发了一整段 skill 文档"。
DESIGN_CATALOG_MARKER = "\n\u2063[[DESIGN_CATALOG]]\u2063\n"


def _load_catalog(name: str) -> str:
    """读取 prompt 文案模板（importlib.resources 保证 zip 包/冻结打包场景可用）。

    模板文件按 VCS 规范以单个换行结尾；原始拼接结果末尾无换行，此处去除。
    """
    text = (
        importlib.resources.files(_CATALOG_PACKAGE)
        .joinpath(name)
        .read_text(encoding="utf-8")
    )
    if text.endswith("\n"):
        text = text[:-1]
    return text


def inject_design_catalog(message: str, visual_style: str | None = None) -> str:
    """Inject design catalog: phased skill loading + theme selection + token reference.

    分阶段加载策略：LLM 按工作流阶段依次加载技能，避免一次性注入过多规则。

    ``visual_style`` 是 PPT 的**视觉风格**（与配色主题正交）：
    - 主题（design_theme）决定色值 / 字体族 / 圆角 / 阴影；
    - 视觉风格决定形状语言、装饰密度、留白节奏、纹理层次。

    用户选中某个风格时，把它那 4 节规则（形状/字体/配色纪律/纹理）全文注入；
    未选时注入「风格目录」让模型自己挑一个（保持原有行为）。
    """
    token_ref = build_token_quick_ref()
    theme_count = len(list_available_themes())
    theme_list = ", ".join(sorted(list_available_themes()))

    # Deck 风格预设（8 种设计语言，帮助 LLM 选择正确的视觉组合）
    try:
        from app.services.ppt.deck_styles import build_deck_styles_text
        deck_styles_text = build_deck_styles_text()
    except Exception:
        deck_styles_text = ""

    # 视觉风格：用户已选 → 注入该风格的完整规则；未选 → 注入 18 种风格目录
    visual_style_text = ""
    try:
        from app.services.ppt.visual_styles_data import list_styles, style_prompt_block

        if visual_style:
            block = style_prompt_block(visual_style)
            if block:
                visual_style_text = (
                    "## 已选定的视觉风格（必须严格遵守）\n\n"
                    f"{block}\n\n"
                    "注意：以上风格只约束**形状语言 / 装饰密度 / 留白节奏 / 字体特征 / "
                    "纹理层次**，不指定任何色值 —— 所有颜色一律通过 `var(--token)` "
                    "引用下方主题，两者组合使用。\n"
                )
            else:
                # 传了未知 id：降级为目录，避免静默用错风格
                visual_style_text = (
                    f"## 视觉风格（未知 id: {visual_style}，请从下列目录自行选择一个）\n\n"
                    + _render_style_catalog(list_styles())
                )
        else:
            visual_style_text = (
                "## 视觉风格目录（与配色主题正交，可用 list_visual_styles 查看详情）\n\n"
                + _render_style_catalog(list_styles())
            )
    except Exception:  # noqa: BLE001 -- 风格注入失败不该阻断生成
        visual_style_text = ""

    current_time = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    body = _load_catalog("design_catalog.md").format(
        theme_count=theme_count,
        theme_list=theme_list,
        token_ref=token_ref,
        deck_styles_text=deck_styles_text,
        current_time=current_time,
    )
    if visual_style_text:
        body = f"{body}\n\n{visual_style_text}"
    return f"{message}{DESIGN_CATALOG_MARKER}\n{body}\n{DESIGN_CATALOG_MARKER}"


def _render_style_catalog(styles: list[dict]) -> str:
    """把风格列表渲染成紧凑目录（id + 中文名 + 一句特征）。"""
    lines = ["| 风格 id | 名称 | 类别 | 特征 |", "|---|---|---|---|"]
    for s in styles:
        lines.append(
            f"| `{s['id']}` | {s['label']} | {s.get('category', '')} | {s.get('summary', s.get('label_en', ''))[:80]} |"
        )
    return "\n".join(lines)


def scan_website_catalog() -> tuple[list[str], int]:
    """扫描 website 模板 package.json 与设计主题数量（同步 IO，供 to_thread 调用）。"""

    templates_dir = WEBSITE_TEMPLATES_DIR
    template_info: list[str] = []
    for stack in ("vanilla", "vue", "react"):
        pkg = templates_dir / stack / "package.json"
        if not pkg.exists():
            continue
        import json
        deps = json.loads(pkg.read_text("utf-8")).get("dependencies", {})
        dep_list = ", ".join(deps.keys()) if deps else "无"
        template_info.append(f"  **{stack}** — 依赖: {dep_list}")

    theme_dir = DESIGN_THEMES_DIR
    theme_count = len(list(theme_dir.glob("*.css"))) if theme_dir.exists() else 0
    return template_info, theme_count


async def inject_website_catalog(message: str) -> str:
    """Inject template structure overview and theme guide for website mode.

    注入段用 ``WEBSITE_CATALOG_MARKER`` 包住：这段是**模型上下文**，
    不是用户说的话。落库/回显前用 ``strip_injected_catalog`` 剥掉，
    否则用户刷新会话会看到自己"发了一大段资源速查文档"。
    """
    template_info, theme_count = await asyncio.to_thread(scan_website_catalog)

    body = _load_catalog("website_catalog.md").format(
        template_info="\n".join(template_info),
        theme_count=theme_count,
    )
    return f"{message}{WEBSITE_CATALOG_MARKER}\n{body}\n{WEBSITE_CATALOG_MARKER}"


# 上传文件指引注入段（orchestrator._build_user_message）——同样是模型上下文，
# 不是用户说的话；落库/回显前必须剥掉，否则用户会看到「## 📎 用户上传了以下文件
# → 路径 … → 用 file_to_md 读取内容」这段工具指引泄露在聊天气泡里。
UPLOADED_FILES_MARKER = "<!-- agentic-uploaded-files -->"


def strip_uploaded_files_hint(text: str) -> str:
    """剥掉注入的上传文件指引段，只留用户原始输入（落库/回显用）。"""
    if not text:
        return text
    start = text.find(UPLOADED_FILES_MARKER)
    if start < 0:
        # 历史数据（无 marker）：按固定开头识别并截断到 --- 分隔符
        head = "## 📎 用户上传了以下文件"
        idx = text.find(head)
        if idx >= 0:
            before = text[:idx].rstrip()
            rest = text[idx:]
            sep = rest.find("\n---\n")
            if sep >= 0:
                return _trim_trailing_sep(before + "\n" + rest[sep + 5:]).lstrip("\n")
        return text
    # 新格式：marker 包住整段（含结尾 ---），整段删除
    end = text.find(UPLOADED_FILES_MARKER, start + len(UPLOADED_FILES_MARKER))
    if end >= 0:
        return (text[:start] + text[end + len(UPLOADED_FILES_MARKER):]).lstrip("\n")
    return text[:start].rstrip()


def strip_injected_catalog(text: str) -> str:
    """剥掉注入的目录文档段，只留用户原始输入（落库/回显用）。

    三代格式都要处理：
    - 新格式：带 ``WEBSITE_CATALOG_MARKER`` / ``DESIGN_CATALOG_MARKER``
      边界（可靠切分）—— website 与 ppt 两种模式各一个；
    - 旧格式（历史数据）：标记之前是直接 ``message + catalog`` 拼接，
      只能按目录文档的固定开头特征识别并截断。历史消息不改库，
      只在读取时剥离 —— 用户不该看到自己"发了一大段资源速查"。
    """
    if not text:
        return text
    for marker in (WEBSITE_CATALOG_MARKER, DESIGN_CATALOG_MARKER):
        if marker in text:
            head, _, _rest = text.partition(marker)
            return head.rstrip()

    # 旧格式：目录文档以「## Website 模式资源速查」「## ⚠️ 工作流顺序」等
    # 标题开头
    for marker_head in _LEGACY_CATALOG_HEADS:
        idx = text.find(marker_head)
        if idx > 0:
            return _trim_trailing_sep(text[:idx])
    return text


def _trim_trailing_sep(text: str) -> str:
    """去掉剥离后残留的分隔线（注入原文是 ``message + "\\n---\\n\\n## …"``，
    截断在标题前会把 ``\\n---`` 留在末尾，用户就看见一个孤零零的 ``---``）。"""
    trimmed = text.rstrip()
    while trimmed.endswith("---"):
        trimmed = trimmed[:-3].rstrip()
    return trimmed


# 历史注入文档的固定开头（见 resources/prompt_catalogs/website_catalog.md）
_LEGACY_CATALOG_HEADS: tuple[str, ...] = (
    "\n---\n\n## Website 模式资源速查",
    "## Website 模式资源速查",
    "\n---\n\n### 设计主题（",
    "### 设计主题（",
    # PPT design_catalog 的旧拼接开头（无 marker 时代）
    "\n---\n\n## ⚠️ 工作流顺序（严格遵守）",
    "## ⚠️ 工作流顺序（严格遵守）",
)


# PPT 编辑提示（artifacts._get_edit_hint）——拼进用户消息的模型上下文，回显需剥掉。
PPT_EDIT_HINT_MARKER = "<!-- agentic-ppt-edit-hint -->"
_PPT_EDIT_HINT_HEAD = "## 注意：当前对话已有 PPT"


def strip_ppt_edit_hint(text: str) -> str:
    """剥掉注入的 PPT 编辑提示段（新旧格式都处理）。"""
    if not text:
        return text
    start = text.find(PPT_EDIT_HINT_MARKER)
    if start >= 0:
        end = text.find(PPT_EDIT_HINT_MARKER, start + len(PPT_EDIT_HINT_MARKER))
        return (text[:start] + (text[end + len(PPT_EDIT_HINT_MARKER):] if end >= 0 else "")).lstrip("\n")
    idx = text.find(_PPT_EDIT_HINT_HEAD)
    if idx < 0:
        return text
    before = text[:idx].rstrip()
    # 旧格式：以 "\n\n---\n## 注意" 开头，向下找结尾「忽略此提示。」
    end_marker = "忽略此提示。"
    end = text.find(end_marker, idx)
    if end >= 0:
        end += len(end_marker)
        return before.rstrip()
    return text


def strip_all_injections(text: str) -> str:
    """剥掉所有拼进用户消息的模型上下文（回显/标题/搜索统一入口）。

    顺序：catalog → 记忆 → 上传文件指引 → PPT 编辑提示。
    """
    if not text:
        return text
    text = strip_injected_catalog(text)
    text = strip_memory_context(text)
    text = strip_uploaded_files_hint(text)
    text = strip_ppt_edit_hint(text)
    return text.strip()


_MEMORY_START = "## 用户记忆（来自历史对话，自动蒸馏）"
_MEMORY_END = "（以上记忆自动注入，回答时自然参考即可，不必显式引用）"

def strip_memory_context(text: str) -> str:
    """剥掉注入的用户记忆块，只留用户原始输入（回显用）。"""
    if not text or not text.startswith(_MEMORY_START):
        return text
    end = text.find(_MEMORY_END)
    if end < 0:
        return text
    end += len(_MEMORY_END)
    rest = text[end:]
    rest = rest.lstrip("\n")
    if rest.startswith("---"):
        rest = rest[3:]
    return rest.lstrip("\n")
