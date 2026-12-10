"""资源完整性回归：data/ 下的只读资产库必须自洽。

三条不变量，每条都对应一次真实事故：

1. **`data/layouts/layouts_index.json` 的条目必须与磁盘上的模板目录一一对应。**
   曾经索引留着 17 条、磁盘只有 10 个目录（7 套中文企业模板没随 restore 提交
   落地），模型按索引挑模板路径 → 目录不存在 → 生成直接失败。
2. **`data/icons/icon_index.json` 必须与真实 SVG 文件一致。**
   图标库通过 GitHub Release 单独分发，索引是生成物；索引与文件漂移时
   `search_icons` 会给出根本不存在的图标名，PPT 里静默少图。
3. **图标/主题目录必须能从代码里解析到真实存在的路径。**
   `templates/icons`（上游 PPT Master 的布局）在本仓库从未存在，但
   `embed_icons.DEFAULT_ICONS_DIR`、`finalize_svg`、`svg_editor` 都曾指向它，
   表现为图标内嵌静默失败、预览里 `<use data-icon>` 全空。

测试环境会把 `AGENT_DATA_DIR` 重定向到临时目录（见 conftest），所以这里一律
按仓库根定位真资产，不走 `app.core.data_path.DATA_DIR`。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
LAYOUTS_DIR = DATA_DIR / "layouts"
ICONS_DIR = DATA_DIR / "icons"
THEMES_DIR = DATA_DIR / "design-themes"


class TestLayoutLibrary:
    def test_index_matches_directories(self):
        """索引条目 ↔ 模板目录必须双向一致（缺目录 = 模型踩空，多目录 = 发现不到）。"""
        index = json.loads((LAYOUTS_DIR / "layouts_index.json").read_text(encoding="utf-8"))
        on_disk = {
            p.name
            for p in LAYOUTS_DIR.iterdir()
            if p.is_dir() and not p.name.startswith((".", "_"))
        }
        assert set(index) == on_disk, (
            f"索引有但磁盘没有: {sorted(set(index) - on_disk)}；"
            f"磁盘有但索引没有: {sorted(on_disk - set(index))}"
        )

    def test_every_template_dir_is_usable(self):
        """每个模板目录至少要有一个页面 SVG 和一份 design_spec.md。"""
        for d in sorted(p for p in LAYOUTS_DIR.iterdir() if p.is_dir()):
            if d.name.startswith((".", "_")):
                continue
            assert (d / "design_spec.md").is_file(), f"{d.name}: 缺 design_spec.md"
            assert list(d.glob("*.svg")), f"{d.name}: 没有任何 SVG 页面"

    def test_index_derivable_from_design_specs(self):
        """索引必须能从 design_spec.md 重新推导 —— 否则它就是手写孤儿。

        直接调用注册脚本（新增模板时用它刷新索引），确保「脚本产出 == 仓库现状」。
        """
        sys.path.insert(0, str(REPO_ROOT / "backend" / "scripts"))
        try:
            import register_layout_template as reg
        finally:
            sys.path.pop(0)

        entries = [reg.parse_spec(d) for d in reg.collect_template_dirs()]
        assert reg.build_index(entries) == json.loads(
            (LAYOUTS_DIR / "layouts_index.json").read_text(encoding="utf-8")
        ), "layouts_index.json 与 design_spec.md 不一致，请运行 scripts/register_layout_template.py"

    def test_readme_quick_index_matches(self):
        """README 的 Quick Index 表格也由同一脚本生成，不能与索引漂移。"""
        sys.path.insert(0, str(REPO_ROOT / "backend" / "scripts"))
        try:
            import register_layout_template as reg
        finally:
            sys.path.pop(0)

        entries = [reg.parse_spec(d) for d in reg.collect_template_dirs()]
        readme = (LAYOUTS_DIR / "README.md").read_text(encoding="utf-8")
        expected = reg.build_table(entries)
        assert expected in readme, (
            "README Quick Index 与 design_spec.md 不一致，"
            "请运行 scripts/register_layout_template.py"
        )

    def test_layout_svgs_are_wellformed(self):
        """模板 SVG 必须是合法 XML（含中文字体的企业模板最容易在迁移时截断）。"""
        import xml.etree.ElementTree as ET

        bad: list[str] = []
        for svg in sorted(LAYOUTS_DIR.rglob("*.svg")):
            try:
                ET.parse(svg)
            except ET.ParseError as exc:  # noqa: PERF203
                bad.append(f"{svg.relative_to(REPO_ROOT)}: {exc}")
        assert not bad, "模板 SVG 解析失败:\n" + "\n".join(bad[:10])

    def test_layout_svg_image_refs_resolve(self):
        """页面 SVG 里引用的位图（logo/背景）必须真实存在，否则出片是空框。"""
        missing: list[str] = []
        pattern = re.compile(r'(?:href|src)="([^"#][^"]*\.(?:png|jpg|jpeg|webp))"')
        for svg in sorted(LAYOUTS_DIR.rglob("*.svg")):
            content = svg.read_text(encoding="utf-8", errors="ignore")
            for ref in pattern.findall(content):
                if not (svg.parent / ref).exists():
                    missing.append(f"{svg.relative_to(REPO_ROOT)} -> {ref}")
        assert not missing, "模板引用的图片缺失:\n" + "\n".join(missing[:10])


class TestIconLibrary:
    def test_icon_index_matches_files(self):
        """icon_index.json 与各库真实 SVG 集合必须一致。"""
        index = json.loads((ICONS_DIR / "icon_index.json").read_text(encoding="utf-8"))
        libs = {
            p.name for p in ICONS_DIR.iterdir() if p.is_dir() and not p.name.startswith(".")
        }
        assert set(index) == libs, f"索引库 {sorted(set(index))} != 目录 {sorted(libs)}"

        for lib, names in index.items():
            actual = {f.stem for f in (ICONS_DIR / lib).glob("*.svg")}
            assert set(names) == actual, (
                f"{lib}: 索引缺 {sorted(actual - set(names))[:5]}，"
                f"索引多 {sorted(set(names) - actual)[:5]}"
            )

    def test_every_icon_is_parseable(self):
        """抽检每个库 20 个图标，确认不是空壳/截断文件。"""
        import xml.etree.ElementTree as ET

        bad: list[str] = []
        for lib in sorted(p for p in ICONS_DIR.iterdir() if p.is_dir()):
            for svg in sorted(lib.glob("*.svg"))[:: max(1, len(list(lib.glob("*.svg"))) // 20)][
                :20
            ]:
                try:
                    root = ET.parse(svg).getroot()
                    assert len(root), f"{svg} 没有子元素"
                except Exception as exc:  # noqa: BLE001
                    bad.append(f"{svg.name}: {exc}")
        assert not bad, "图标文件损坏:\n" + "\n".join(bad[:10])


class TestResourcePathWiring:
    """代码里的资源路径必须落在真实目录上（这条挡的是 templates/icons 那类漂移）。

    注意：测试环境把 ``AGENT_DATA_DIR`` 重定向到临时目录，所以 ``ICONS_DIR``
    在测试进程里指向 ``<tmp>/data/icons``（不存在是正常的）。这里断言的是
    **派生关系**（``DATA_DIR/icons``）+ 仓库真资产存在，而不是常量本身存在。
    """

    def test_icons_dir_constant_derives_from_data_dir(self):
        from app.core.data_path import DATA_DIR, ICONS_DIR as CODE_ICONS_DIR

        assert CODE_ICONS_DIR == DATA_DIR / "icons", (
            f"ICONS_DIR 必须派生自 DATA_DIR，实际 {CODE_ICONS_DIR}"
        )
        # 仓库真资产（非重定向）必须存在，否则部署/开发环境同样拿不到图标
        assert (ICONS_DIR / "tabler-outline").is_dir()
        assert (ICONS_DIR / "icon_index.json").is_file()

    def test_embed_icons_default_dir_is_the_real_library(self):
        from app.core.data_path import ICONS_DIR as CODE_ICONS_DIR
        from app.services.ppt.svg_finalize.embed_icons import DEFAULT_ICONS_DIR

        assert DEFAULT_ICONS_DIR == CODE_ICONS_DIR, (
            f"embed_icons 默认目录 {DEFAULT_ICONS_DIR} 与 ICONS_DIR {CODE_ICONS_DIR} 不一致"
        )

    def test_embed_icons_standalone_fallback_is_repo_data(self, monkeypatch):
        """裸脚本模式（app 包不可导入）必须回落到仓库自己的 data/icons。"""
        import sys as _sys

        from app.services.ppt.svg_finalize import embed_icons

        # None in sys.modules 会让 `from app.core.data_path import ...` 抛 ImportError
        monkeypatch.setitem(_sys.modules, "app.core.data_path", None)
        assert embed_icons._default_icons_dir() == ICONS_DIR, (
            "裸脚本回落的图标目录应为仓库 data/icons"
        )

    def test_icon_embedding_actually_works(self):
        """端到端最小验证：占位符真的能被替换成路径数据。"""
        from app.services.ppt.svg_finalize.embed_icons import process_svg_string

        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
            '<use data-icon="tabler-outline/home" x="0" y="0" width="48" height="48" fill="#123456"/>'
            "</svg>"
        )
        out, count = process_svg_string(svg, ICONS_DIR)
        assert count == 1, "图标占位符没有被替换"
        assert "<path" in out and "data-icon" not in out

    def test_theme_dir_has_parseable_tokens(self):
        from app.services.ppt.theme_token_resolver import parse_theme_css

        css_files = sorted(THEMES_DIR.glob("*.css"))
        assert len(css_files) >= 200, f"主题库文件数异常: {len(css_files)}"
        for css in css_files[:: max(1, len(css_files) // 10)]:
            tokens = parse_theme_css(css.read_text(encoding="utf-8"))
            assert "--bg" in tokens, f"{css.name} 缺少 --bg token"

    def test_no_code_references_legacy_templates_dir(self):
        """禁止再出现 `<...>/templates/icons|layouts|charts` 这类历史路径。

        `templates/` 是上游 PPT Master 的目录布局，本仓库从未有它；资源统一在
        `data/` 下，且必须经 `app.core.data_path` 常量访问。
        """
        legacy = re.compile(r"['\"]templates['\"]\s*/\s*['\"](icons|layouts|charts)['\"]")
        offenders: list[str] = []
        for py in (REPO_ROOT / "backend" / "app").rglob("*.py"):
            text = py.read_text(encoding="utf-8", errors="ignore")
            for line_no, line in enumerate(text.splitlines(), 1):
                if legacy.search(line):
                    offenders.append(f"{py.relative_to(REPO_ROOT)}:{line_no}")
        assert not offenders, "仍在使用历史 templates/ 路径:\n" + "\n".join(offenders)


class TestChartLibrary:
    def test_charts_index_matches_files(self):
        charts_dir = DATA_DIR / "charts"
        index = json.loads((charts_dir / "charts_index.json").read_text(encoding="utf-8"))
        keys = set(index.get("charts", {}))
        on_disk = {p.stem for p in charts_dir.glob("*.svg")}
        assert keys == on_disk, (
            f"索引有但磁盘没有: {sorted(keys - on_disk)[:5]}；"
            f"磁盘有但索引没有: {sorted(on_disk - keys)[:5]}"
        )


@pytest.mark.parametrize(
    "relative",
    [
        "data/icons",
        "data/layouts",
        "data/charts",
        "data/design-themes",
        "data/design-systems",
        "data/website-templates",
        "data/skills",
    ],
)
def test_readonly_asset_dirs_exist_and_nonempty(relative: str):
    target = REPO_ROOT / relative
    assert target.is_dir(), f"{relative} 缺失"
    assert any(target.iterdir()), f"{relative} 是空目录"
