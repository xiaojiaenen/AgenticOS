from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

from app.services.agent.native.plugins import PluginContext  # wuwei 退役 A5-3 移植

DEFAULT_TIMEOUT_SECONDS = 30
DEFAULT_OUTPUT_LIMIT = 12_000

# revision 允许的字符集：commit hash / tag / branch / HEAD~2 / HEAD^ / @{u} 等。
# 不允许以 `-` 开头 —— 否则模型可控的字符串会变成 git 的**选项**，
# 例如 `git show --output=/etc/cron.d/x` 会把内容写到任意可写路径
# （git_show 声明为无副作用、免审批，且暴露给子代理，提示注入可直接借它落文件）。
_REVISION_RE = re.compile(r"^[A-Za-z0-9._/@^~{}\-]{1,120}$")


def _validate_revision(revision: str) -> str:
    """校验 git revision 参数，拒绝选项注入与非法字符。"""
    value = (revision or "").strip()
    if not value:
        raise ValueError("revision 不能为空")
    if value.startswith("-"):
        raise ValueError(f"非法的 revision（不得以 - 开头）: {revision}")
    if not _REVISION_RE.match(value):
        raise ValueError(f"非法的 revision: {revision}")
    if ".." in value and value.count("..") > 1:
        # 允许 A..B，但拒绝更复杂的注入式表达式
        raise ValueError(f"非法的 revision: {revision}")
    return value


def _resolve_workspace(workspace: str = ".") -> Path:
    from app.core.data_path import enforce_session_workspace

    root = enforce_session_workspace(workspace)
    if not root.exists():
        raise FileNotFoundError(f"workspace 不存在: {workspace}")
    if not root.is_dir():
        raise NotADirectoryError(f"workspace 不是目录: {workspace}")
    return root


def _resolve_workspace_path(path: str, *, workspace: str = ".") -> Path:
    root = _resolve_workspace(workspace)
    target = (root / path).resolve()
    if target != root and root not in target.parents:
        raise ValueError(f"路径必须位于 workspace 内: {path}")
    return target


def _truncate(text: str, *, limit: int) -> tuple[str, bool]:
    if limit <= 0 or len(text) <= limit:
        return text, False
    return text[:limit], True


def _run_git(
    args: list[str],
    *,
    workspace: str = ".",
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    max_output_chars: int = DEFAULT_OUTPUT_LIMIT,
) -> dict[str, Any]:
    root = _resolve_workspace(workspace)
    command = ["git", *args]
    try:
        result = subprocess.run(
            command,
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        stdout, stdout_truncated = _truncate(exc.stdout or "", limit=max_output_chars)
        stderr, stderr_truncated = _truncate(exc.stderr or "", limit=max_output_chars)
        return {
            "ok": False,
            "command": command,
            "error": {
                "type": "ToolTimeout",
                "message": f"git 命令执行超时（>{timeout_seconds} 秒）",
                "retryable": True,
            },
            "stdout": stdout,
            "stderr": stderr,
            "stdout_truncated": stdout_truncated,
            "stderr_truncated": stderr_truncated,
        }

    stdout, stdout_truncated = _truncate(result.stdout, limit=max_output_chars)
    stderr, stderr_truncated = _truncate(result.stderr, limit=max_output_chars)
    return {
        "ok": result.returncode == 0,
        "command": command,
        "returncode": result.returncode,
        "stdout": stdout,
        "stderr": stderr,
        "stdout_truncated": stdout_truncated,
        "stderr_truncated": stderr_truncated,
    }


def setup(ctx: PluginContext) -> None:
    @ctx.tool_registry.tool(name="git_status", description="查看 workspace 内 Git 仓库状态。", display_name="Git状态")
    def git_status(workspace: str = ".", short: bool = True) -> dict[str, Any]:
        """查看 Git 状态。

        :param workspace: Git 仓库目录
        :param short: 是否使用短格式
        """
        args = ["status", "--short", "--branch"] if short else ["status"]
        return _run_git(args, workspace=workspace)

    @ctx.tool_registry.tool(name="git_diff", description="查看 workspace 内 Git diff。", display_name="Git差异")
    def git_diff(
        path: str = "",
        staged: bool = False,
        workspace: str = ".",
        max_output_chars: int = DEFAULT_OUTPUT_LIMIT,
    ) -> dict[str, Any]:
        """查看 Git diff。

        :param path: 可选，相对 workspace 的文件路径
        :param staged: 是否查看已暂存 diff
        :param workspace: Git 仓库目录
        :param max_output_chars: 最大返回字符数
        """
        args = ["diff"]
        if staged:
            args.append("--staged")
        if path:
            _resolve_workspace_path(path, workspace=workspace)
            args.extend(["--", path])
        return _run_git(args, workspace=workspace, max_output_chars=max_output_chars)

    @ctx.tool_registry.tool(name="git_log", description="查看 Git 提交日志。", display_name="Git日志")
    def git_log(
        limit: int = 10,
        workspace: str = ".",
        max_output_chars: int = DEFAULT_OUTPUT_LIMIT,
    ) -> dict[str, Any]:
        """查看 Git 提交日志。

        :param limit: 最多返回提交数
        :param workspace: Git 仓库目录
        :param max_output_chars: 最大返回字符数
        """
        safe_limit = max(1, min(int(limit), 100))
        return _run_git(
            ["log", "--oneline", "--decorate", f"-{safe_limit}"],
            workspace=workspace,
            max_output_chars=max_output_chars,
        )

    @ctx.tool_registry.tool(name="git_show", description="查看某个 Git revision 的内容或统计。", display_name="Git查看")
    def git_show(
        revision: str = "HEAD",
        stat_only: bool = True,
        workspace: str = ".",
        max_output_chars: int = DEFAULT_OUTPUT_LIMIT,
    ) -> dict[str, Any]:
        """查看 Git revision。

        :param revision: commit hash、tag、branch 或 HEAD
        :param stat_only: 是否只显示统计信息
        :param workspace: Git 仓库目录
        :param max_output_chars: 最大返回字符数
        """
        safe_revision = _validate_revision(revision)
        args = ["show", "--stat", safe_revision] if stat_only else ["show", safe_revision]
        return _run_git(args, workspace=workspace, max_output_chars=max_output_chars)

    @ctx.tool_registry.tool(
        name="git_add",
        description="暂存 workspace 内的指定文件。",
        side_effect=True,
        requires_approval=True,
        display_name="Git暂存",
    )
    def git_add(path: str, workspace: str = ".") -> dict[str, Any]:
        """暂存文件。

        :param path: 相对 workspace 的文件路径
        :param workspace: Git 仓库目录
        """
        _resolve_workspace_path(path, workspace=workspace)
        return _run_git(["add", "--", path], workspace=workspace)

    @ctx.tool_registry.tool(
        name="git_commit",
        description="创建 Git commit。通常应配合 HITL 审批使用。",
        side_effect=True,
        requires_approval=True,
        display_name="Git提交",
    )
    def git_commit(message: str, workspace: str = ".") -> dict[str, Any]:
        """创建 Git commit。

        :param message: commit message
        :param workspace: Git 仓库目录
        """
        if not message.strip():
            raise ValueError("commit message 不能为空")
        return _run_git(["commit", "-m", message], workspace=workspace)
