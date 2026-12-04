"""回归：PPT 导出链路必须能把网络图片真正内联进 PPTX。

背景（P0 缺陷，2026-12-04 修复）：
``align_embed_images._resolve_image_path`` 里写的是
``from app.services.intranet_policy import guard_url`` —— 该模块没有这个符号
（``guard_url`` 在 ``intranet_client``），ImportError 被下面的
``except Exception: return None`` 吞掉。后果：

1. 所有 http(s) 图片都解析成 None → 不被 base64 内联 → 导出时
   ``drawingml_elements`` 找不到文件抛 FileNotFoundError → 转换器跳过该元素
   → **每一份带网络配图的 PPT 导出都在静默丢图**；
2. 本该执行的 SSRF 门禁也没执行（ImportError 发生在调用之前）。

而 prompt 明确要求封面/章节页必须用 ``search_images`` 的 URL 图片，
所以这不是边缘 case，是主路径破损。
"""

from __future__ import annotations

import sys
import types


from app.services.ppt.svg_finalize import align_embed_images


def test_guard_url_imported_from_intranet_client():
    """门禁符号必须存在于 intranet_client（而不是 intranet_policy）。"""
    from app.services.intranet_client import guard_url  # noqa: F401

    # intranet_policy 不导出 guard_url —— 若将来有人把它加回去，这里会提醒
    # 我们统一入口（两个入口会让"同一策略两处实现"重演）。
    import app.services.intranet_policy as policy

    assert not hasattr(policy, "guard_url"), (
        "guard_url 应只在 intranet_client 中定义；出现第二个入口会导致策略分叉"
    )


def test_blocked_url_returns_none_and_logs(monkeypatch, tmp_path, caplog):
    """被策略拦截的 URL 返回 None，并留下 WARNING（不是静默）。"""
    calls: list[str] = []

    def _fake_guard(url: str) -> None:
        calls.append(url)
        raise PermissionError("内网地址不允许")

    monkeypatch.setattr(
        "app.services.intranet_client.guard_url", _fake_guard, raising=True
    )

    with caplog.at_level("WARNING"):
        result = align_embed_images._resolve_image_path(
            "http://169.254.169.254/latest/meta-data/", tmp_path
        )

    assert result is None
    assert calls, "guard_url 必须被调用（不能因 ImportError 跳过）"
    assert any("blocked by intranet policy" in rec.message for rec in caplog.records)


def test_https_image_downloaded_and_cached(monkeypatch, tmp_path):
    """放行的 URL 会被下载到 svg_dir/_tmp_images 并返回本地路径。"""
    monkeypatch.setattr("app.services.intranet_client.guard_url", lambda url: None)

    fake_httpx = types.SimpleNamespace()

    class _Resp:
        status_code = 200
        content = b"\x89PNG\r\n\x1a\nfakepng"

        def raise_for_status(self) -> None:
            return None

    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, url):
            return _Resp()

    fake_httpx.Client = _Client
    monkeypatch.setitem(sys.modules, "httpx", fake_httpx)

    path = align_embed_images._resolve_image_path(
        "https://example.com/photo.png", tmp_path
    )

    assert path is not None, "https 图片必须被下载（修复前这里是 None）"
    assert path.is_file()
    assert path.read_bytes().startswith(b"\x89PNG")
    assert path.parent.name == "_tmp_images"


def test_download_failure_is_logged_not_silent(monkeypatch, tmp_path, caplog):
    """下载异常要留痕，便于排查"导出丢图"。"""
    monkeypatch.setattr("app.services.intranet_client.guard_url", lambda url: None)

    class _Boom:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, url):
            raise RuntimeError("connection reset")

    import httpx as real_httpx

    monkeypatch.setattr(real_httpx, "Client", _Boom)

    with caplog.at_level("WARNING"):
        result = align_embed_images._resolve_image_path(
            "https://example.com/x.png", tmp_path
        )

    assert result is None
    assert any("image download failed" in rec.message for rec in caplog.records)
