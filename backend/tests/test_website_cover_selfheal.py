"""封面自愈回归：作品库打开时给缺封面的已部署站点补截一次。

线上实测：所有历史网站作品的 ``cover_path`` 为空，作品库全是通用占位图 ——
部署时的 fire-and-forget 截图任务在进程重启/失败后不会重试。
"""

import asyncio

import pytest

from app.services import website_deploy_service as svc


class _Row:
    def __init__(self, slug="u9_sdemo_v1", visibility="public", token=None):
        self.project_slug = slug
        self.visibility = visibility
        self.access_token = token


def test_self_heal_skipped_in_test_env(monkeypatch):
    """测试环境不拉起 Chromium（作品库端点被大量测试调用）。"""
    monkeypatch.setattr(svc, "_cover_attempted", set())
    svc._schedule_missing_cover(_Row())
    assert "u9_sdemo_v1" not in svc._cover_attempted


def test_self_heal_schedules_capture_once(monkeypatch):
    """开发/生产环境：缺封面 → 后台补截一次；已尝试过不重复。"""
    monkeypatch.setattr(svc, "_cover_attempted", set())
    from app.core import config as cfg

    monkeypatch.setattr(cfg.get_settings(), "environment", "development")

    calls: list[tuple[str, str]] = []

    async def fake_capture(slug, url):
        calls.append((slug, url))
        return True

    from app.services import website_cover_service as covers

    monkeypatch.setattr(covers, "_has_cover", lambda slug: False)
    monkeypatch.setattr(covers, "capture_and_store", fake_capture)

    async def main():
        svc._schedule_missing_cover(_Row())
        svc._schedule_missing_cover(_Row())  # 第二次应被 attempted 拦住
        await asyncio.sleep(0.05)

    asyncio.run(main())
    assert len(calls) == 1
    assert calls[0][0] == "u9_sdemo_v1"
    assert "/sites/u9_sdemo_v1/" in calls[0][1]
    assert "u9_sdemo_v1" in svc._cover_attempted


def test_self_heal_skips_when_cover_exists(monkeypatch):
    monkeypatch.setattr(svc, "_cover_attempted", set())
    from app.core import config as cfg

    monkeypatch.setattr(cfg.get_settings(), "environment", "development")
    from app.services import website_cover_service as covers

    monkeypatch.setattr(covers, "_has_cover", lambda slug: True)
    monkeypatch.setattr(covers, "capture_and_store", lambda *a: pytest.fail("不该截图"))

    svc._schedule_missing_cover(_Row())
    assert "u9_sdemo_v1" not in svc._cover_attempted
