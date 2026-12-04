"""回归：PPT 字体栈检查不得与 deck_styles 的推荐值互相矛盾（P1-17）。

背景：`deck_styles.py` 给 14 个风格定义了 `font_display` / `font_body`，
统一用 `Inter, Noto Sans SC, sans-serif` / `Playfair Display, Noto Serif SC, serif`
这类栈。而 `svg_quality_checker._check_fonts` 要求「栈的最后一个具体字体族
必须 PPT-safe」，安全集里**没有** Noto / Inter / Playfair —— 于是每份 deck
的每一页都产生一条 "Font stack does not end on a PPT-safe family" 告警。

这份告警永远是噪声（推荐值与检查值互相矛盾），既淹没真正的字体问题，
也让模型误以为自己做错了。
"""
from __future__ import annotations


from app.services.ppt.deck_styles import DECK_STYLES
from app.services.ppt.svg_quality_checker import SVGQualityChecker

# 与 checker 内部保持一致的 generic 兜底族（这些会被剥离后再看 tail）
GENERIC = {"sans-serif", "serif", "monospace", "cursive", "fantasy", "system-ui"}


def _tail(stack: str) -> str:
    parts = [p.strip().strip('"').strip("'").lower() for p in stack.split(",")]
    concrete = [p for p in parts if p and p not in GENERIC]
    return concrete[-1] if concrete else ""


def _svg_with_font(stack: str) -> str:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 720" '
        'width="1280" height="720">'
        '<rect x="0" y="0" width="1280" height="720" fill="var(--surface-1)"/>'
        f'<text x="64" y="120" font-size="48" font-family="{stack}">标题</text>'
        "</svg>"
    )


def test_all_deck_style_fonts_pass_checker(tmp_path):
    """deck_styles 推荐的每一个字体栈都必须通过 checker（无字体告警）。"""
    checker = SVGQualityChecker()
    failures: list[str] = []
    for style_name, style in DECK_STYLES.items():
        for key in ("font_display", "font_body"):
            stack = style.get(key)
            if not stack:
                continue
            f = tmp_path / f"{style_name}-{key}.svg"
            f.write_text(_svg_with_font(stack), encoding="utf-8")
            result = checker.check_file(str(f), "ppt169")
            font_warnings = [
                w for w in result.get("warnings", []) if "PPT-safe" in w
            ]
            if font_warnings:
                failures.append(f"{style_name}.{key} ({stack}) → {font_warnings[0]}")
    assert not failures, "以下推荐字体栈被误报为不安全：\n" + "\n".join(failures)


def test_actually_unsafe_font_still_warns(tmp_path):
    """反向检查：真正不安全的字体必须仍然告警（不能把检查做废）。"""
    checker = SVGQualityChecker()
    f = tmp_path / "unsafe.svg"
    f.write_text(_svg_with_font("SomeRandomFont123, sans-serif"), encoding="utf-8")
    result = checker.check_file(str(f), "ppt169")
    assert any("PPT-safe" in w for w in result.get("warnings", [])), (
        "真正不安全的字体没有告警 —— 检查被削弱了"
    )


def test_noto_tails_are_recognized():
    """Noto / Inter 系列必须被识别为安全尾族。"""
    safe_tails = {"noto sans sc", "noto serif sc", "inter", "jetbrains mono", "playfair display"}
    tails = {_tail(s["font_display"]) for s in DECK_STYLES.values()}
    tails |= {_tail(s["font_body"]) for s in DECK_STYLES.values()}
    unknown = tails - safe_tails - {"microsoft yahei", "arial", "consolas"}
    assert not unknown, f"出现未归类的字体尾族：{unknown}"
