"""实时预览必须注入**真实主题变量**，与最终成品一致。

历史故障（用户报「实时预览跟真实的不一致」）：``/ppt/slides`` 直接返回
``save_slide`` 写下的原始 SVG。模型用 ``var(--bg)`` 等主题变量，但预览页面
没有定义这些 CSS 变量 —— 无值即初始值，``fill`` 变成黑色，第 2/3 页整页发黑
（第 1 页有实拍图看起来正常，容易误判）。

修复：``_enrich_preview_slides`` 按首个 SVG 的 ``data-theme`` 载入主题 token，
注入 ``:root{...}`` 供 ``var()`` 解析，并内嵌图标占位符 —— 与最终成品的
``prepare_svg_preview`` 同一套语义。
"""

from pathlib import Path

import pytest

from app.api.v1.endpoints.agent import _enrich_preview_slides


@pytest.fixture(autouse=True)
def _real_theme_dir(monkeypatch):
    """测试环境 DATA_DIR 被重定向到临时目录，主题 CSS 不在那里。

    这个用例要验证「真实主题 token 被注入」，所以把主题目录指回仓库
    data/design-themes，并清掉可能已被其它用例污染的空 token 缓存。
    """
    from app.services.ppt import theme_token_resolver as ttr

    themes = Path(__file__).resolve().parents[2] / "data" / "design-themes"
    monkeypatch.setattr(ttr, "_THEMES_DIR", themes)
    monkeypatch.setattr(ttr, "_token_cache", {}, raising=False)
    yield
    ttr._token_cache.clear()


def _svg(data_theme: str | None, body: str = '<rect width="1280" height="720" fill="var(--bg)"/>') -> str:
    theme_attr = f' data-theme="{data_theme}"' if data_theme else ""
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 720"{theme_attr}>'
        f"{body}</svg>"
    )


class TestEnrichPreviewSlides:
    def test_themed_svg_gets_real_theme_tokens(self):
        """data-theme=cafe 的 SVG → 注入 cafe 主题 token，而不是蓝白兜底。"""
        out = _enrich_preview_slides([(1, _svg("cafe"), 0.0)])[0][1]
        assert ".ppt-live-slide{" in out
        assert 'class="ppt-live-slide"' in out
        assert "--bg:#f9f7f5" in out, "没有注入 cafe 的真实背景色"
        # 不允许旧的蓝白兜底覆盖主题
        assert "--accent:#2563eb" not in out
        # <style> 必须在开标签之后（合法子节点），不能插进 attributes 里
        assert out.startswith('<svg class="ppt-live-slide"')
        assert out.index(".ppt-live-slide{") > out.index(">")

    def test_bare_svg_falls_back_to_default_theme(self):
        """没有 data-theme 的裸 SVG → 用默认主题 token 兜底（避免全黑）。"""
        bare = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 720"><rect fill="#fff"/></svg>'
        out = _enrich_preview_slides([(1, bare, 0.0)])[0][1]
        assert ".ppt-live-slide{" in out and "--bg:" in out

    def test_unknown_theme_falls_back_to_apple(self):
        out = _enrich_preview_slides([(1, _svg("no-such-theme-xyz"), 0.0)])[0][1]
        assert "--bg:#ffffff" in out

    def test_empty_input_is_noop(self):
        assert _enrich_preview_slides([]) == []

    def test_svg_with_existing_defs_keeps_content(self):
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 720" data-theme="cafe">'
            "<defs><linearGradient id='g'/></defs>"
            '<rect fill="var(--bg)"/></svg>'
        )
        out = _enrich_preview_slides([(1, svg, 0.0)])[0][1]
        assert "<linearGradient id='g'/>" in out
        assert ".ppt-live-slide{" in out


class TestEndpointUsesEnricher:
    """锁住端点接线：改回「直接返回原文」会让测试立刻失败。"""

    def test_endpoint_calls_enricher(self):
        from pathlib import Path

        src = Path(__file__).resolve().parents[1] / "app/api/v1/endpoints/agent.py"
        text = src.read_text(encoding="utf-8")
        assert "_enrich_preview_slides(raw)" in text
