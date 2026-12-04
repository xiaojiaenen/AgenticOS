"""回归：PPTX 导出的相对图片与实体顺序（P1-20）。

背景：导出时 SVG 被写进一个**全新的临时目录**，而 SVG 里的
`xlink:href="./assets/x.png"` 是相对产物原始目录的 → 在 tempdir 里解析不到
→ 图片内联失败 → 导出后图片全丢（网页预览却有图）。

第二点：HTML 命名实体（`&nbsp;` / `&mdash;`）在严格 XML 里是未定义实体，
`ET.parse` 直接抛错。此前实体修复排在图片内联**之后** —— 含实体的页在
图片那一步就解析失败、整页图片被跳过。
"""
from __future__ import annotations

from pathlib import Path


from app.services.agent.artifacts import (
    _normalize_svg_entities,
    _resolve_relative_assets,
)


class TestNormalizeSvgEntities:
    def test_named_entities_converted(self):
        out = _normalize_svg_entities('<text>a&nbsp;b&mdash;c&copy;</text>')
        assert "&#160;" in out
        assert "&#8212;" in out
        assert "&#169;" in out
        assert "&nbsp;" not in out

    def test_bare_ampersand_escaped(self):
        out = _normalize_svg_entities("<text>Tom & Jerry</text>")
        assert "&amp;" in out

    def test_existing_entities_preserved(self):
        out = _normalize_svg_entities("<text>&amp; &lt; &#160; &#x2014;</text>")
        # 已有的实体/数字引用不能被二次转义
        assert "&amp;amp;" not in out
        assert "&amp;lt;" not in out
        assert "&#160;" in out

    def test_self_closing_br_hr(self):
        out = _normalize_svg_entities("<br><hr>")
        assert "<br/>" in out
        assert "<hr/>" in out


class TestResolveRelativeAssets:
    def test_relative_path_rewritten(self, tmp_path):
        src = tmp_path / "artifact"
        (src / "assets").mkdir(parents=True)
        img = src / "assets" / "pic.png"
        img.write_bytes(b"\x89PNG")

        svg = '<image xlink:href="./assets/pic.png"/>'
        out = _resolve_relative_assets(svg, src, tmp_path / "tmp")
        assert img.as_posix() in out

    def test_absolute_path_untouched(self, tmp_path):
        src = tmp_path / "artifact"
        src.mkdir()
        svg = '<image xlink:href="/abs/path/pic.png"/>'
        assert _resolve_relative_assets(svg, src, tmp_path) == svg

    def test_data_uri_untouched(self, tmp_path):
        src = tmp_path / "artifact"
        src.mkdir()
        svg = '<image xlink:href="data:image/png;base64,AAAA"/>'
        assert _resolve_relative_assets(svg, src, tmp_path) == svg

    def test_http_url_untouched(self, tmp_path):
        src = tmp_path / "artifact"
        src.mkdir()
        svg = '<image href="https://example.com/x.png"/>'
        assert _resolve_relative_assets(svg, src, tmp_path) == svg

    def test_traversal_rejected(self, tmp_path):
        """../ 逃逸必须保持原样（不解析到产物目录之外）。"""
        src = tmp_path / "artifact"
        src.mkdir()
        outside = tmp_path / "secret.png"
        outside.write_bytes(b"x")
        svg = '<image xlink:href="../secret.png"/>'
        out = _resolve_relative_assets(svg, src, tmp_path)
        assert out == svg, "越界路径不该被重写"

    def test_missing_file_untouched(self, tmp_path):
        src = tmp_path / "artifact"
        src.mkdir()
        svg = '<image xlink:href="./assets/nope.png"/>'
        assert _resolve_relative_assets(svg, src, tmp_path) == svg


def test_entity_normalization_runs_before_image_inline():
    """源码级：实体归一化必须发生在图片处理之前。"""
    src = (
        Path(__file__).resolve().parents[1]
        / "app"
        / "services"
        / "agent"
        / "artifacts.py"
    ).read_text(encoding="utf-8")
    idx = src.find("with tempfile.TemporaryDirectory() as tmpdir")
    assert idx != -1
    block = src[idx : idx + 3000]
    entity_pos = block.find("_normalize_svg_entities(svg_content)")
    align_pos = block.find("_align_images(svg_path")
    assert entity_pos != -1, "缺少实体归一化调用"
    assert align_pos != -1, "缺少图片内联调用"
    assert entity_pos < align_pos, "实体归一化必须在图片内联之前"
