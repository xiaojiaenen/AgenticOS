"""回归：沙箱的凭据剥离与 Windows 进程树终止（§5.2）。

两个独立缺陷：

1. **`_SENSITIVE_ENV` 只有 9 项**，漏掉本项目实际使用的多类凭据
   （`EXTERNAL_SYSTEM_ENCRYPTION_KEY`、SOPS 注入的键等）——
   沙箱里跑 `env` 就能把外部系统加密密钥读走。
2. **Windows 上超时只杀 shell**：Windows 没有 `killpg`，
   此前直接 `proc.kill()`，npm 派生的子进程继续往 node_modules 写，
   留下半截原生二进制（rollup 的 `.node` 被截断）。
"""
from __future__ import annotations

from pathlib import Path

from app.services.sandbox import _is_sensitive_env

SOURCE = (
    Path(__file__).resolve().parents[1] / "app" / "services" / "sandbox.py"
)


class TestSensitiveEnvStripping:
    def test_project_specific_keys_are_stripped(self):
        """本项目专有凭据必须被剥离。"""
        for key in (
            "EXTERNAL_SYSTEM_ENCRYPTION_KEY",
            "AUTH_SECRET_KEY",
            "OPENAI_API_KEY",
            "DATABASE_URL",
        ):
            assert _is_sensitive_env(key), f"{key} 未被剥离"

    def test_sops_keys_are_stripped(self):
        for key in ("SOPS_FILE", "SOPS_AGE_KEY", "SOPS_AGE_KEY_FILE"):
            assert _is_sensitive_env(key), f"{key} 未被剥离"

    def test_pattern_matching_catches_unknown_names(self):
        """名单外的新凭据变量名也要靠模式匹配拦住。"""
        for key in (
            "MY_NEW_SERVICE_API_KEY",
            "SOME_RANDOM_SECRET",
            "DB_PASSWORD",
            "GITHUB_TOKEN",
            "SOME_PRIVATE_KEY",
            "AZURE_CREDENTIAL",
            "APP_ENCRYPTION_KEY",
        ):
            assert _is_sensitive_env(key), f"{key} 未被模式匹配拦住"

    def test_normal_vars_not_stripped(self):
        """正常变量不能被误剥（剥离过度会让 npm/node 构建失败）。"""
        for key in (
            "PATH",
            "HOME",
            "LANG",
            "NODE_ENV",
            "TMPDIR",
            "SHELL",
            "PYTHONPATH",
        ):
            assert not _is_sensitive_env(key), f"{key} 被误剥"

    def test_sanitize_env_actually_removes(self, monkeypatch, tmp_path):
        """端到端：_sanitize_env 的结果里不能有敏感键。"""
        monkeypatch.setenv("EXTERNAL_SYSTEM_ENCRYPTION_KEY", "leak-me")
        monkeypatch.setenv("SOME_NEW_API_KEY", "leak-me-too")
        monkeypatch.setenv("PATH", "/usr/bin")

        from app.services.sandbox import Sandbox

        # 构造最小实例（不走 __init__ 的重后端探测）
        sb = Sandbox.__new__(Sandbox)
        sb.workspace = tmp_path
        sb.extra_env = {}
        env = sb._sanitize_env()

        assert "EXTERNAL_SYSTEM_ENCRYPTION_KEY" not in env
        assert "SOME_NEW_API_KEY" not in env
        assert "PATH" in env, "PATH 被误删会让命令无法执行"


class TestWindowsProcessTreeKill:
    def test_windows_branch_uses_taskkill(self):
        """Windows 分支必须用 taskkill /T（终止进程树）而不是单进程 kill。"""
        src = SOURCE.read_text(encoding="utf-8")
        idx = src.find("async def _kill_process_group")
        assert idx != -1
        block = src[idx : idx + 2600]
        assert 'sys.platform == "win32"' in block, "缺少 Windows 分支"
        assert "taskkill" in block, "Windows 分支未用 taskkill"
        assert '"/T"' in block, "taskkill 未带 /T（只杀 shell 不杀树）"
        assert '"/F"' in block, "taskkill 未带 /F"

    def test_waits_for_process_exit(self):
        """终止后必须等进程真正退出，否则调用方读到半截文件。"""
        src = SOURCE.read_text(encoding="utf-8")
        idx = src.find("async def _kill_process_group")
        block = src[idx : idx + 2600]
        assert "proc.wait()" in block, "终止后未等待进程退出"

    def test_posix_branch_still_uses_killpg(self):
        """POSIX 分支的 killpg 行为不能丢。"""
        src = SOURCE.read_text(encoding="utf-8")
        idx = src.find("async def _kill_process_group")
        block = src[idx : idx + 2600]
        assert "killpg" in block
        assert "getpgid" in block
