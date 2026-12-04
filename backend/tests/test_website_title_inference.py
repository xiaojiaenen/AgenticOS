"""回归：部署作品名兜底（站点 <title>）与目录可读权限。

线上实测：管理员批准后作品库卡片标题显示「继续」（会话标题），且公开站点
404 —— 发布目录由 mkdtemp 生成（0700），nginx worker 非 root 无法读取。
"""

from pathlib import Path

from app.services.website_deploy_service import _infer_title_from_dist


def test_infers_site_title_from_dist(tmp_path: Path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text(
        "<html><head><title>墨记 · 个人博客</title></head><body></body></html>",
        encoding="utf-8",
    )
    assert _infer_title_from_dist(dist) == "墨记 · 个人博客"


def test_generic_template_title_ignored(tmp_path: Path):
    dist = tmp_path / "dist"
    dist.mkdir()
    for generic in ("Vite App", "Vue App", "My Website", ""):
        (dist / "index.html").write_text(
            f"<html><head><title>{generic}</title></head><body></body></html>",
            encoding="utf-8",
        )
        assert _infer_title_from_dist(dist) is None


def test_missing_index_returns_none(tmp_path: Path):
    assert _infer_title_from_dist(tmp_path / "nope") is None
