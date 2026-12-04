"""回归：deck_styles 推荐的主题必须真实存在于 data/design-themes/。

背景（P3，2026-12-04）：deck_styles.py 的 recommended_themes 里曾列
`klein-blue` / `synthwave`，但磁盘上没有对应 CSS。模型按推荐选了之后，
`_detect_theme_name_from_svg` 校验失败 → 回退 apple → `var(--token)` 全部
未解析 → 预览整页发黑。用户看到的是"生成了一页黑屏"，根因却在推荐表里。
"""
from __future__ import annotations

from pathlib import Path

from app.services.ppt.deck_styles import DECK_STYLES

# 测试环境把 DATA_DIR 隔离到临时目录，主题文件不在那里。
# 这里直接从仓库根定位真实的主题目录（这个测试守的是"仓库里的推荐表
# 与仓库里的主题文件是否一致"，与运行时 DATA_DIR 无关）。
_REPO_THEMES_DIR = Path(__file__).resolve().parents[2] / "data" / "design-themes"


def test_all_recommended_themes_exist_on_disk():
    missing: list[str] = []
    for style_name, style in DECK_STYLES.items():
        for theme in style.get("recommended_themes", []):
            if not (_REPO_THEMES_DIR / f"{theme}.css").is_file():
                missing.append(f"{style_name}: {theme}")
    assert not missing, f"推荐了不存在的主题（会导致预览整页发黑）: {missing}"


def test_themes_dir_available():
    # 防止测试在错误的工作目录下跑出假阳性
    assert _REPO_THEMES_DIR.is_dir()
    assert len(list(_REPO_THEMES_DIR.glob("*.css"))) > 100
