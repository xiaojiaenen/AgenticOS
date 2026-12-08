"""Website-scoped file tools — wraps wuwei built-in file tools.

When a website project directory is set (via copy_template), all file
operations automatically resolve relative paths against that directory
instead of the project root.  This prevents the AI from accidentally
writing files into the AgenticOS source tree.
"""

from __future__ import annotations

import pathlib
from pathlib import Path

from app.services.agent.native.builtin.file import (
    _collect_files,
    _truncate_text,
    DEFAULT_READ_LIMIT,
)
from app.services.agent.native.tool_registry import ToolRegistry

from app.core.data_path import current_workspace_dir, get_current_website_dir


# 本模块注册的全部工具名。注册前按此清单清场，避免与内置插件/独立注册冲突。
_SCOPED_FILE_TOOL_NAMES = (
    "read_text_file",
    "write_text_file",
    "append_text_file",
    "replace_text_in_file",
    "delete_file",
    "list_files",
    "file_to_md",
)


def _unregister_if_exists(registry: ToolRegistry, name: str) -> None:
    """移除已注册的同名工具（wuwei 的 register() 拒绝重名）。"""
    existing = registry.get(name)
    if existing is not None:
        registry.unregister(existing)


def _effective_workspace() -> str:
    """解析本次工具调用应该以哪个目录为根。

    优先级：
      1. website 模式已绑定项目目录 → 用它（建站工具链依赖这个语义）
      2. website 模式但绑定丢失 → 按 user/session 前缀探测最新项目目录
      3. 否则 → 当前会话工作区 ``data/workspaces/u<uid>/s<sid>/``

    **绝不回退到 ``"."``**：那等于把进程 cwd（容器里是 ``/app``，含后端源码与
    全部用户数据）当成用户的 workspace。会话上下文缺失时抛错，让上层看到
    真实原因，而不是悄悄把 AI 放进 /app。
    """
    from app.core.data_path import get_current_response_mode

    # 只有 website 模式才认网站项目绑定。会话级缓存（_website_dir_cache）
    # 会跨轮保留，同一会话切到「通用助手」后 ContextVar 里仍可能是旧项目
    # 目录 —— 不按模式隔离的话，通用模式的文件工具会悄悄绑到网站项目，
    # 表现为「工作区根目录在轮次间漂移」，读写位置完全不可预测。
    if get_current_response_mode() == "website":
        wd = get_current_website_dir()
        if wd:
            return wd

    # 绑定丢失兜底（线上实测）：LangGraph 每个工具调用跑在独立 task，
    # ``copy_template`` 里 set() 的 ContextVar 不会回写父上下文 —— 同一轮里
    # 后续文件工具看不到刚复制的项目目录；后端重启也会清空进程内缓存。
    # 此时若仍是 website 模式，按 user/session 前缀探测最新项目目录，
    # 绝不能落到会话工作区（否则读 js/main.js 全是「文件不存在」）。
    if get_current_response_mode() == "website":
        try:
            from app.tools.website_tools import _resolve_current_project

            project = _resolve_current_project()
        except Exception:  # noqa: BLE001 —— 探测失败走会话工作区
            project = None
        if project is not None:
            from app.core.data_path import set_current_website_dir

            set_current_website_dir(str(project))
            return str(project)

    workspace = current_workspace_dir(create=True)
    if workspace is None:
        raise RuntimeError(
            "文件工具缺少会话上下文（user_id / session_id 未设置），"
            "无法确定工作区。这是服务端调用顺序问题，不是用户操作问题。"
        )
    _ensure_workspace_layout(str(workspace))
    return str(workspace)


# 已确认布局就绪的工作区路径。工具调用是热路径（一轮对话可能几十次），
# 每次都两次 mkdir 实测约 0.2ms/次，且随调用次数线性累积；缓存后只在
# 首次进入该工作区时落盘一次。
#
# 用 set 而非单个标记：同一进程会服务多个会话。集合本身无上限风险 ——
# 每个元素只是一个路径字符串，且工作区数量远小于会话数量级。
_layout_ready: set[str] = set()


def _scope_roots() -> list[Path]:
    """本次调用允许访问的两个根：当前网站项目 + 当前会话工作区。"""
    roots: list[Path] = [Path(_effective_workspace()).resolve()]
    session_ws = current_workspace_dir(create=False)
    if session_ws is not None:
        resolved = Path(session_ws).resolve()
        if resolved not in roots:
            roots.append(resolved)
    return roots


def _root_containing(target: Path) -> Path:
    for root in _scope_roots():
        if target == root or root in target.parents:
            return root
    raise ValueError(
        f"路径不在当前项目/会话工作区内: {target}。"
        "项目文件请用相对路径（如 index.html、src/main.js）；"
        "如果这是本会话的网站项目，请让用户切换到「网站工程师」智能体后再修改，"
        "不要在通用模式下反复尝试。"
    )


# 网站类产物扩展名：这些文件写进工作区时统一归到 outputs/ 下。
#
# 为什么（2026-12-08）：模型常把多文件网站写在会话工作区**根目录**
# （index.html / css/style.css / js/app.js）。产物列表只扫 outputs/，
# 于是用户在侧栏看不到、也预览不了；而下载整个目录后本地打开又完全正常，
# 表现成"生成了但找不到"。统一归位到 outputs/ 后，产物收集、预览、
# 下载三条路径的根就一致了。
_SITE_OUTPUT_EXTS = frozenset({
    "html", "htm", "css", "js", "mjs", "jsx", "ts", "tsx",
    "json", "svg", "png", "jpg", "jpeg", "webp", "gif", "ico",
    "woff", "woff2", "ttf", "eot", "map",
})
# 这些文件名即便在根目录也**不**归位（工程配置属于项目根，不是产物）
_ROOT_KEEP = frozenset({
    "package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock",
    "vite.config.js", "vite.config.ts", "tsconfig.json",
    "README.md", "readme.md", ".gitignore",
})


def _maybe_redirect_to_outputs(target: Path, ws: Path) -> Path:
    """把写在**工作区根目录**的网站类文件重定向到 ``outputs/`` 下。

    只在三种条件同时成立时生效，避免误伤普通文件工具用法：
      1. 目标就在工作区根（不是已经在 outputs/ 或其它子目录里）；
      2. 扩展名属于网站类产物；
      3. 文件名不在「工程配置保留名单」里。

    子目录结构保留（``css/style.css`` → ``outputs/css/style.css``），
    这样 html 里的相对引用在 outputs/ 下依然成立。
    """
    try:
        rel = target.relative_to(ws)
    except ValueError:
        return target  # 不在本工作区内（虚拟路径等）：不处理
    if not rel.parts or rel.parts[0] == "outputs":
        return target
    if rel.name.lower() in _ROOT_KEEP:
        return target
    if rel.suffix.lower().lstrip(".") not in _SITE_OUTPUT_EXTS:
        return target
    redirected = ws / "outputs" / rel
    redirected.parent.mkdir(parents=True, exist_ok=True)
    return redirected


def _resolve_scoped_path(path: str) -> Path:
    """解析作用域内路径，并兼容内置文件工具的 data/ 虚拟绝对路径。

    为什么需要这一层：DeepAgents 内置的 ``ls`` / ``glob`` / ``read_file``
    以 ``data/`` 为根，模型看到并自然复用的是 ``/websites/<slug>/src/x.js``
    这类虚拟绝对路径；而本模块的 ``read_text_file`` / ``write_text_file``
    以项目目录为根。两套路径语义并存时，模型会拿虚拟路径调作用域工具，
    得到「路径必须位于 workspace 内」，然后在两套工具间反复试错
    （线上实测：一次修复跑出 30+ 次失败调用）。

    这里把落在**当前项目或当前会话工作区**内的虚拟路径归一成目标路径；
    越界仍然拒绝 —— 不因为兼容路径写法而扩大可访问范围。
    """
    raw = (path or "").strip() or "."
    ws = Path(_effective_workspace()).resolve()
    if raw.startswith("/"):
        from app.core.data_path import DATA_DIR

        candidate = (Path(DATA_DIR) / raw.lstrip("/")).resolve()
        _root_containing(candidate)
        return candidate
    target = (ws / raw).resolve()
    if target != ws and ws not in target.parents:
        raise ValueError(
            f"路径必须位于 workspace 内: {raw}。"
            "项目文件请用相对路径（如 index.html、src/main.js）。"
        )
    return target


def _ensure_workspace_layout(workspace: str) -> None:
    """首次进入时补齐 uploads/ outputs/ 两个子目录（幂等，带进程内缓存）。

    不补的话 AI 第一次 ``list_files(".")`` 会看到一个空目录，无法知道该把
    产出放哪；``uploads/`` 不存在时上传工具也无处落地。
    """
    from app.core.data_path import WORKSPACE_OUTPUTS, WORKSPACE_UPLOADS

    if workspace in _layout_ready:
        return
    root = pathlib.Path(workspace)
    for name in (WORKSPACE_UPLOADS, WORKSPACE_OUTPUTS):
        (root / name).mkdir(parents=True, exist_ok=True)
    _layout_ready.add(workspace)


def register_website_file_tools(registry: ToolRegistry) -> None:
    """注册「作用域文件工具」。

    调用时机：必须**在卸载 wuwei 内置 file 插件之后**，否则同名工具会冲突。

    作用域规则见 :func:`_effective_workspace`：website 模式用项目目录，
    其它模式用会话工作区。所有模式共用这一套工具，避免出现「general 模式
    用的是内置插件（workspace='.'）→ 看到 /app」这种不一致。
    """
    try:
        _ensure_workspace_layout(_effective_workspace())
    except RuntimeError:
        # 注册阶段可能还没有会话上下文（例如应用启动时枚举工具），
        # 这时不阻断注册；真正调用工具时会再次解析并给出明确错误。
        pass

    # 先清掉同名旧工具。wuwei 的 ToolRegistry.register() 拒绝重名，
    # 而 `file_to_md` 在本模块之外还有一处独立注册（factory 的
    # `if "file" not in builtin_tools` 分支），内置 file 插件也会注册它。
    for tool_name in _SCOPED_FILE_TOOL_NAMES:
        _unregister_if_exists(registry, tool_name)

    @registry.tool(
        name="read_text_file",
        description="读取当前工作区内的文本文件。网站模式根目录是当前项目，其他模式是会话工作区。优先用相对路径（如 css/style.css）；也接受 ls/glob 显示的 /websites/... 虚拟路径。",
        display_name="读取文本文件",
    )
    def read_text_file(
        path: str, max_chars: int = DEFAULT_READ_LIMIT,
    ) -> dict:
        target = _resolve_scoped_path(path)
        if not target.is_file():
            raise FileNotFoundError(f"文件不存在: {path}")
        # 二进制文件（xlsx/docx/pdf/图片）用 utf-8 读必然抛 invalid start byte，
        # 模型只会反复重试同一工具。提前判定并给出正确的替代工具。
        from app.services.agent.native.builtin.file import _binary_file_hint

        hint = _binary_file_hint(target)
        if hint:
            return {"ok": False, "path": str(target), "error": "binary_file",
                    "content": "", "message": hint}
        try:
            text = target.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            text = target.read_text(encoding="utf-8", errors="replace")
        content, truncated = _truncate_text(text, max_chars=max_chars)
        return {
            "ok": True,
            "path": str(target),
            "content": content,
            "truncated": truncated,
            "size_chars": len(text),
        }

    @registry.tool(
        name="write_text_file",
        description="写入当前工作区内的文本文件。网站模式根目录是当前项目，其他模式是会话工作区。优先用相对路径（如 src/main.js）；也接受 /websites/... 虚拟路径。已有文件会被覆盖。",
        side_effect=True,
        requires_approval=True,
        display_name="写入文本文件",
    )
    def write_text_file(
        path: str,
        content: str,
        # 网站项目里的文件全部来自模板复制/本会话生成：默认覆盖，否则模型每次
        # 改模板都要先失败一次（"文件已存在，设置 overwrite=true 可覆盖"）。
        overwrite: bool = True,
    ) -> dict:
        target = _resolve_scoped_path(path)
        # 网站类文件写在工作区根时归位到 outputs/（见 helper 注释）
        ws = Path(_effective_workspace()).resolve()
        redirected = _maybe_redirect_to_outputs(target, ws)
        if redirected != target:
            # 根目录已有同名旧文件时一并搬走，避免"改了一份、预览另一份"
            if target.is_file():
                try:
                    target.replace(redirected)
                except OSError:
                    pass
            target = redirected
        if target.exists() and target.is_dir():
            raise IsADirectoryError(f"目标是目录，不能写入文件: {path}")
        if target.exists() and not overwrite:
            raise FileExistsError(
                f"文件已存在: {path}。设置 overwrite=true 可覆盖。"
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return {
            "ok": True,
            "path": str(target),
            # 明确告诉模型真实落点，避免它下次还按原路径读写
            "workspace_relative": str(target.relative_to(ws)) if ws in target.parents or target.parent == ws else str(target),
            "bytes": len(content.encode("utf-8")),
        }

    @registry.tool(
        name="append_text_file",
        description="追加内容到当前工作区内的文本文件。优先用相对路径；也接受 /websites/... 虚拟路径。",
        side_effect=True,
        requires_approval=True,
        display_name="追加文本文件",
    )
    def append_text_file(
        path: str, content: str,
    ) -> dict:
        target = _resolve_scoped_path(path)
        if target.exists() and target.is_dir():
            raise IsADirectoryError(f"目标是目录，不能追加文件: {path}")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as f:
            f.write(content)
        return {"ok": True, "path": str(target), "bytes": len(content.encode("utf-8"))}

    @registry.tool(
        name="replace_text_in_file",
        description="修改当前工作区内文本文件：把 old_text 替换为 new_text。优先用相对路径；也接受 /websites/... 虚拟路径。",
        side_effect=True,
        requires_approval=True,
        display_name="替换文件内容",
    )
    def replace_text_in_file(
        path: str,
        old_text: str,
        new_text: str,
        count: int = -1,
    ) -> dict:
        if not old_text:
            raise ValueError("old_text 不能为空")
        target = _resolve_scoped_path(path)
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

    @registry.tool(
        name="delete_file",
        description="删除当前工作区内的单个文件（不删目录）。优先用相对路径；也接受 /websites/... 虚拟路径。",
        side_effect=True,
        requires_approval=True,
        display_name="删除文件",
    )
    def delete_file(path: str) -> dict:
        target = _resolve_scoped_path(path)
        if not target.exists():
            raise FileNotFoundError(f"文件不存在: {path}")
        if not target.is_file():
            raise IsADirectoryError(f"只允许删除文件，不允许删除目录: {path}")
        target.unlink()
        return {"ok": True, "path": str(target), "deleted": True}

    @registry.tool(
        name="list_files",
        description="列出当前工作区内指定目录下的文件和子目录（默认递归 3 层，最多 200 项）。优先用相对路径；也接受 /websites/... 虚拟路径。",
        display_name="列出文件",
    )
    def list_files(
        path: str = ".",
        max_depth: int = 3,
        max_files: int = 200,
    ) -> dict:
        target = _resolve_scoped_path(path)
        if not target.exists():
            raise FileNotFoundError(f"路径不存在: {path}")
        if not target.is_dir():
            raise NotADirectoryError(f"路径不是目录: {path}")
        workspace_root = _root_containing(target)
        entries, truncated = _collect_files(target, max_depth, max_files, workspace_root)
        return {
            "ok": True,
            "path": str(target.relative_to(workspace_root)),
            "files": entries,
            "count": len(entries),
            "truncated": truncated,
        }

    @registry.tool(
        name="file_to_md",
        description="将文件转换为 markdown 供大模型阅读，支持常见文本文件、pptx、docx、xlsx、xls、pdf 等。优先用相对路径；也接受 /websites/... 虚拟路径。",
        display_name="文件转Markdown",
    )
    def file_to_md(path: str):
        from markitdown import MarkItDown

        target = _resolve_scoped_path(path)
        try:
            md_converter = MarkItDown()
            result = md_converter.convert(str(target))
        except Exception as e:
            return str(e)
        if result is None or result.text_content.strip() == "":
            return "转换失败，该文件无法转换"
        return result.text_content

