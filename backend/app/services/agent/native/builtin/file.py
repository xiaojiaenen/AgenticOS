"""File 工具插件 — workspace 内文件操作"""

import json
import mimetypes
from pathlib import Path

from app.services.agent.native.plugins import PluginContext  # wuwei 退役 A5-3 移植

DEFAULT_READ_LIMIT = 20_000


def _resolve_workspace_path(path: str, *, workspace: str = ".") -> Path:
    from app.core.data_path import enforce_session_workspace

    root = enforce_session_workspace(workspace)
    target = (root / path).resolve()
    if target != root and root not in target.parents:
        raise ValueError(f"路径必须位于 workspace 内: {path}")
    return target


def _truncate_text(text: str, *, max_chars: int = DEFAULT_READ_LIMIT) -> tuple[str, bool]:
    if max_chars <= 0 or len(text) <= max_chars:
        return text, False
    return text[:max_chars], True


# 二进制/结构化文档扩展名 → 该用哪个工具读
_BINARY_READ_GUIDE: dict[str, str] = {
    ".xlsx": 'Excel 表格请用 load_data_file(path="{p}") 读取（保留数值精度，输出 JSON/CSV）；'
             "要看排版/公式全貌可用 file_to_md(path=\"{p}\")",
    ".xls": 'Excel 表格请用 load_data_file(path="{p}") 读取（保留数值精度）；'
            "要看排版可用 file_to_md(path=\"{p}\")",
    ".xlsm": 'Excel 表格请用 load_data_file(path="{p}") 读取（保留数值精度）',
    ".csv": 'CSV 请用 load_data_file(path="{p}") 读取成数据（输出 JSON/CSV，保留数值类型）',
    ".docx": 'Word 文档请用 file_to_md(path="{p}") 转成 Markdown 后阅读',
    ".doc": 'Word 文档请用 file_to_md(path="{p}") 转成 Markdown 后阅读',
    ".pdf": 'PDF 请用 file_to_md(path="{p}") 转成 Markdown 后阅读',
    ".pptx": 'PPTX 请用 convert_pptx_to_svg(file_path="{p}") 转换后处理（不要当文本读）',
    ".ppt": 'PPTX 请用 convert_pptx_to_svg(file_path="{p}") 转换后处理（不要当文本读）',
    ".zip": "压缩包不能直接读取，请让用户解压后上传，或用 Python 脚本处理",
}

_IMAGE_READ_EXTS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".svg"})


def _binary_file_hint(target: Path) -> str | None:
    """二进制文件返回「该用哪个工具」的指引；文本文件返回 None。"""
    ext = target.suffix.lower()
    rel = target.name
    if ext in _IMAGE_READ_EXTS:
        return (
            f"这是图片文件（{ext}），不能用文本工具读取。"
            "图片内容会随用户消息以多模态形式提供给你；如需处理请让用户重新发送。"
        )
    guide = _BINARY_READ_GUIDE.get(ext)
    if guide:
        return f"这是二进制文件（{ext}），不能用 read_text_file/read_file 读。{guide.format(p=rel)}"
    # 未知扩展名：按魔数嗅探（前 4KB 含 NUL 即视为二进制）
    try:
        head = target.read_bytes()[:4096]
    except OSError:
        return None
    if b"\x00" in head:
        return (
            f"文件 {rel} 看起来是二进制内容（含 NUL 字节），不能用文本工具读取。"
            "如果是表格请用 load_data_file，如果是文档请用 file_to_md。"
        )
    return None


def _collect_files(
    root: Path,
    max_depth: int,
    max_files: int,
    workspace_root: Path,
) -> tuple[list[dict[str, str | int]], bool]:
    """
    递归收集目录内容，返回 (结果列表, 是否截断)。

    :param root: 当前遍历的绝对路径目录
    :param max_depth: 剩余递归深度，0 表示不再进入子目录
    :param max_files: 最多收集的文件/目录数
    :param workspace_root: workspace 根目录，用于计算相对路径
    """
    entries: list[dict[str, str | int]] = []
    try:
        items = sorted(root.iterdir(), key=lambda p: (p.is_file(), p.name))
    except PermissionError:
        return entries, False

    for item in items:
        if len(entries) >= max_files:
            return entries, True

        rel_path = str(item.relative_to(workspace_root))
        if item.is_dir():
            entries.append(
                {
                    "path": rel_path,
                    "type": "dir",
                    "size_bytes": 0,
                }
            )
            if max_depth > 0:
                sub_entries, truncated = _collect_files(
                    item,
                    max_depth - 1,
                    max_files - len(entries),
                    workspace_root,
                )
                entries.extend(sub_entries)
                if truncated:
                    return entries, True
        else:
            try:
                size = item.stat().st_size
            except OSError:
                size = 0
            entries.append(
                {
                    "path": rel_path,
                    "type": "file",
                    "size_bytes": size,
                }
            )

    return entries, False


def setup(ctx: PluginContext) -> None:
    @ctx.tool_registry.tool(
        name="file_to_md",
        description=(
            "将文件转换为 markdown供大模型阅读，支持常见文本文件、pptx,docx,xlsx,xls,pdf 等。"
        ),
        display_name="文件转Markdown",
    )
    def file_to_md(path: str):
        try:
            try:
                from markitdown import MarkItDown
            except ImportError:
                return json.dumps({
                    "ok": False,
                    "error": {
                        "type": "MissingDependency",
                        "message": "file_to_md 需要 markitdown：pip install 'wuwei[markitdown]' 或 pip install markitdown",
                    },
                }, ensure_ascii=False)
            md_converter = MarkItDown()
            target = _resolve_workspace_path(path)
            result = md_converter.convert(str(target))
        except Exception as e:
            return str(e)
        if result is None or result.text_content.strip() == "":
            return "转换失败，该文件无法转换"
        return result.text_content

    @ctx.tool_registry.tool(
        name="read_text_file",
        description="读取 workspace 内的文本文件内容。默认最多返回 20000 字符。",
        display_name="读取文本文件",
    )
    def read_text_file(
        path: str, max_chars: int = DEFAULT_READ_LIMIT, workspace: str = "."
    ) -> dict:
        """读取文本文件。

        :param path: 相对 workspace 的文件路径
        :param max_chars: 最多返回字符数，避免超长文件撑爆上下文
        :param workspace: 工作区根目录，默认当前目录
        """
        target = _resolve_workspace_path(path, workspace=workspace)
        if not target.is_file():
            raise FileNotFoundError(f"文件不存在: {path}")

        # 二进制文件（xlsx/docx/pdf/图片…）不能用 utf-8 读 —— 直接读会抛
        # "invalid start byte"，模型看到这个报错只会反复重试同一工具
        # （线上实测：xlsx 被 read_file / read_text_file 各试一遍）。
        # 这里提前判定并返回**正确的替代工具指引**，让模型一次就走到对的路径。
        binary_hint = _binary_file_hint(target)
        if binary_hint:
            return {
                "ok": False,
                "path": str(target),
                "error": "binary_file",
                "content": "",
                "message": binary_hint,
            }

        try:
            text = target.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            # 未列进白名单的编码（GBK 文本等）：退化为容错解码，别让工具直接失败
            text = target.read_text(encoding="utf-8", errors="replace")
        content, truncated = _truncate_text(text, max_chars=max_chars)
        return {
            "ok": True,
            "path": str(target),
            "content": content,
            "truncated": truncated,
            "size_chars": len(text),
        }

    @ctx.tool_registry.tool(
        name="write_text_file",
        description="写入 workspace 内的文本文件。默认不覆盖已有文件，overwrite=true 时才覆盖。",
        side_effect=True,
        requires_approval=True,
        display_name="写入文本文件",
    )
    def write_text_file(
        path: str,
        content: str,
        overwrite: bool = False,
        workspace: str = ".",
    ) -> dict:
        """写入文本文件。

        :param path: 相对 workspace 的文件路径
        :param content: 要写入的文本内容
        :param overwrite: 是否覆盖已有文件
        :param workspace: 工作区根目录，默认当前目录
        """
        target = _resolve_workspace_path(path, workspace=workspace)
        if target.exists() and target.is_dir():
            raise IsADirectoryError(f"目标是目录，不能写入文件: {path}")
        if target.exists() and not overwrite:
            raise FileExistsError(f"文件已存在，设置 overwrite=true 才能覆盖: {path}")

        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        # 登记到文件注册表（产物库据此展示模型写出的文件）
        try:
            from app.core.data_path import get_current_session_id, get_current_user_id
            from app.services.workspace_files_service import register_file

            ws_root = enforce_session_workspace(workspace)
            rel = str(target.relative_to(ws_root)) if ws_root in target.parents else None
            if rel:
                register_file(
                    user_id=get_current_user_id(),
                    session_id=get_current_session_id(),
                    rel_path=rel,
                    kind="text", source="write_text_file",
                    mime=mimetypes.guess_type(rel)[0] or "text/plain",
                    size=len(content.encode("utf-8")),
                )
        except Exception:  # noqa: BLE001
            pass
        return {"ok": True, "path": str(target), "bytes": len(content.encode("utf-8"))}

    @ctx.tool_registry.tool(
        name="append_text_file",
        description="向 workspace 内的文本文件末尾追加内容，文件不存在时会创建。",
        side_effect=True,
        requires_approval=True,
        display_name="追加文本文件",
    )
    def append_text_file(path: str, content: str, workspace: str = ".") -> dict:
        """追加文本文件。

        :param path: 相对 workspace 的文件路径
        :param content: 要追加的文本内容
        :param workspace: 工作区根目录，默认当前目录
        """
        target = _resolve_workspace_path(path, workspace=workspace)
        if target.exists() and target.is_dir():
            raise IsADirectoryError(f"目标是目录，不能追加文件: {path}")

        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as file:
            file.write(content)
        return {"ok": True, "path": str(target), "bytes": len(content.encode("utf-8"))}

    @ctx.tool_registry.tool(
        name="replace_text_in_file",
        description="修改 workspace 内文本文件：把 old_text 替换为 new_text。",
        side_effect=True,
        requires_approval=True,
        display_name="替换文件内容",
    )
    def replace_text_in_file(
        path: str,
        old_text: str,
        new_text: str,
        count: int = -1,
        workspace: str = ".",
    ) -> dict:
        """替换文件中的文本。

        :param path: 相对 workspace 的文件路径
        :param old_text: 要查找的旧文本
        :param new_text: 替换后的新文本
        :param count: 最大替换次数，-1 表示全部替换
        :param workspace: 工作区根目录，默认当前目录
        """
        if not old_text:
            raise ValueError("old_text 不能为空")

        target = _resolve_workspace_path(path, workspace=workspace)
        if not target.is_file():
            raise FileNotFoundError(f"文件不存在: {path}")

        text = target.read_text(encoding="utf-8")
        occurrences = text.count(old_text)
        if occurrences == 0:
            raise ValueError("未找到 old_text，文件未修改")

        max_replace = count if count is not None and count >= 0 else occurrences
        updated = text.replace(old_text, new_text, max_replace)
        target.write_text(updated, encoding="utf-8")
        return {
            "ok": True,
            "path": str(target),
            "replacements": min(occurrences, max_replace),
        }

    @ctx.tool_registry.tool(
        name="delete_file",
        description="删除 workspace 内的单个文件。只删除文件，不删除目录。",
        side_effect=True,
        requires_approval=True,
        display_name="删除文件",
    )
    def delete_file(path: str, workspace: str = ".") -> dict:
        """删除文件。

        :param path: 相对 workspace 的文件路径
        :param workspace: 工作区根目录，默认当前目录
        """
        target = _resolve_workspace_path(path, workspace=workspace)
        if not target.exists():
            raise FileNotFoundError(f"文件不存在: {path}")
        if not target.is_file():
            raise IsADirectoryError(f"只允许删除文件，不允许删除目录: {path}")

        target.unlink()
        return {"ok": True, "path": str(target), "deleted": True}

    @ctx.tool_registry.tool(
        name="list_files",
        description="列出 workspace 内指定目录下的文件和子目录（默认递归 3 层，最多返回 200 项）。",
        display_name="列出文件",
    )
    def list_files(
        path: str = ".",
        max_depth: int = 3,
        max_files: int = 200,
        workspace: str = ".",
    ) -> dict:
        """列出目录内容。

        :param path: 相对 workspace 的目录路径，默认根目录
        :param max_depth: 最大递归深度，0 表示仅当前目录，默认 3
        :param max_files: 最多返回的文件/目录数，默认 200
        :param workspace: 工作区根目录，默认当前目录
        :return: 包含 ok, path, files, truncated 等字段的结果字典
        """
        target = _resolve_workspace_path(path, workspace=workspace)
        if not target.exists():
            raise FileNotFoundError(f"路径不存在: {path}")
        if not target.is_dir():
            raise NotADirectoryError(f"路径不是目录: {path}")

        from app.core.data_path import enforce_session_workspace

        workspace_root = enforce_session_workspace(workspace)
        entries, truncated = _collect_files(
            target,
            max_depth,
            max_files,
            workspace_root,
        )

        return {
            "ok": True,
            "path": str(target.relative_to(workspace_root)),
            "files": entries,
            "count": len(entries),
            "truncated": truncated,
        }
