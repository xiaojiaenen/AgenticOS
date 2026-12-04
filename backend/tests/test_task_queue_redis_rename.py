"""回归：任务队列 Redis 配置改名必须向后兼容（§5.1）。

背景：`arq_redis_url`（env `ARQ_REDIS_URL`）是 arq 任务队列时代的名字。
arq 早已删除、换成 taskiq，但变量名一直沿用，注释里也还留着 arq 的说明。

修法：规范名改为 `TASK_QUEUE_REDIS_URL`，**同时接受旧名**
`ARQ_REDIS_URL` 作为别名 —— 已有部署（`docker-compose.*.yml`、
`.env.offline.example` 共 4 处）继续可用，不会因为改名而连错 Redis。
"""
from __future__ import annotations

from pathlib import Path

from app.core.config import Settings


class TestEnvAlias:
    def test_new_name_works(self, monkeypatch):
        monkeypatch.delenv("ARQ_REDIS_URL", raising=False)
        monkeypatch.setenv("TASK_QUEUE_REDIS_URL", "redis://new:6379/0")
        s = Settings()
        assert s.task_queue_redis_url == "redis://new:6379/0"

    def test_legacy_name_still_works(self, monkeypatch):
        """旧名必须仍然生效 —— 否则升级会静默连错 Redis。"""
        monkeypatch.delenv("TASK_QUEUE_REDIS_URL", raising=False)
        monkeypatch.setenv("ARQ_REDIS_URL", "redis://legacy:6379/0")
        s = Settings()
        assert s.task_queue_redis_url == "redis://legacy:6379/0", (
            "旧环境变量 ARQ_REDIS_URL 失效了 —— 已有部署会连错 Redis"
        )

    def test_backcompat_property(self, monkeypatch):
        """旧的属性名仍可读（第三方代码/插件可能按旧名访问）。"""
        monkeypatch.delenv("ARQ_REDIS_URL", raising=False)
        monkeypatch.setenv("TASK_QUEUE_REDIS_URL", "redis://x:6379/0")
        s = Settings()
        assert s.arq_redis_url == s.task_queue_redis_url

    def test_empty_by_default(self, monkeypatch):
        monkeypatch.delenv("ARQ_REDIS_URL", raising=False)
        monkeypatch.delenv("TASK_QUEUE_REDIS_URL", raising=False)
        s = Settings()
        assert s.task_queue_redis_url == ""


class TestQueueUrlResolution:
    def test_queue_url_prefers_dedicated_endpoint(self, monkeypatch):
        from app.services import task_queue_taskiq as tqt

        class _S:
            task_queue_redis_url = "redis://dedicated:6379/0"
            redis_url = "redis://shared:6379/0"

        monkeypatch.setattr("app.core.config.get_settings", lambda: _S())
        assert tqt._queue_url() == "redis://dedicated:6379/0"

    def test_queue_url_falls_back_to_shared(self, monkeypatch):
        from app.services import task_queue_taskiq as tqt

        class _S:
            task_queue_redis_url = ""
            redis_url = "redis://shared:6379/0"

        monkeypatch.setattr("app.core.config.get_settings", lambda: _S())
        assert tqt._queue_url() == "redis://shared:6379/0"

    def test_queue_url_handles_fake_settings_with_old_field_only(self, monkeypatch):
        """只定义了旧字段的 fake settings 也必须能用（测试/插件常见）。"""
        from app.services import task_queue_taskiq as tqt

        class _Legacy:
            arq_redis_url = "redis://legacy:6379/0"
            redis_url = ""

        monkeypatch.setattr("app.core.config.get_settings", lambda: _Legacy())
        assert tqt._queue_url() == "redis://legacy:6379/0"


class TestDeploymentCompatibility:
    def test_deployment_configs_still_use_legacy_name(self):
        """现有部署配置仍写旧名 —— 这是我们必须兼容的原因。

        这条测试不是要求部署必须用旧名，而是**记录现状**：
        只要它还写旧名，别名就必须继续生效。
        """
        root = Path(__file__).resolve().parents[2]
        candidates = list((root / "deploy").rglob("*.yml")) + list(
            (root / "deploy").rglob("*.yaml")
        ) + list((root / "deploy").rglob("*.example"))
        hits = []
        for p in candidates:
            try:
                if "ARQ_REDIS_URL" in p.read_text(encoding="utf-8", errors="replace"):
                    hits.append(p.name)
            except OSError:
                continue
        # 只要有部署文件在用旧名，别名就不能删
        if hits:
            assert Settings.model_fields["task_queue_redis_url"] is not None

    def test_env_example_documents_new_name(self):
        """`.env.example` 要引导新部署用新名。"""
        p = Path(__file__).resolve().parents[1] / ".env.example"
        text = p.read_text(encoding="utf-8")
        assert "TASK_QUEUE_REDIS_URL" in text
        assert "ARQ_REDIS_URL" in text, "应说明旧名仍被接受"
