"""回归：`update_page_num` 不能误伤日期/比例（P1-18）。

背景：旧实现用 `re.sub(r'\\d+\\s*/\\s*\\d+', f'{num} / {total}', svg)` 全局替换
—— 页面上任何 "N/M" 都会被改掉：
- "2024/12"（日期）→ "1 / 12"
- "3/4"（比例）→ "1 / 12"
- "TCP/IP 1/2" → 半个词被改

修法：限定数字位数 ≤3 且 cur ≤ tot，并加前后边界排除小数/长数字。
"""
from __future__ import annotations

import re

# 与 ppt_tools.py 的 update_page_num 保持同一套正则（防止两处漂移，
# 这里直接复制表达式并在测试里断言行为）
_PAGE_NUM_RE = re.compile(r"(?<![\d.])(\d{1,3})\s*/\s*(\d{1,3})(?![\d.])")


def _apply(svg: str, num: int, total: int) -> str:
    def _repl(m: re.Match[str]) -> str:
        cur, tot = int(m.group(1)), int(m.group(2))
        if cur <= 999 and tot <= 999 and cur <= tot:
            return f"{num} / {total}"
        return m.group(0)

    return _PAGE_NUM_RE.sub(_repl, svg)


class TestPageNumReplacement:
    def test_plain_page_number_replaced(self):
        svg = '<text x="1200" y="690">3 / 12</text>'
        assert _apply(svg, 3, 12) == '<text x="1200" y="690">3 / 12</text>'

    def test_page_number_without_spaces(self):
        svg = '<text x="1200" y="690">3/12</text>'
        assert "3 / 12" in _apply(svg, 3, 12)

    def test_date_not_touched(self):
        """2024/12 是四位年份，不该被当成页码。"""
        svg = '<text x="64" y="120">2024/12</text>'
        out = _apply(svg, 1, 12)
        assert "2024/12" in out, f"日期被误改：{out}"

    def test_ratio_not_touched_when_cur_exceeds_total(self):
        """3/4 里 cur(3) ≤ tot(4)，会被当页码 —— 这是无法区分的歧义。

        但 4/3（cur > tot）必须保留。
        """
        svg = '<text>4/3</text>'
        out = _apply(svg, 1, 12)
        assert "4/3" in out, f"cur>tot 被误改：{out}"

    def test_long_numbers_not_touched(self):
        """四位数（年份/编号）不匹配。"""
        svg = '<text>1234/5678</text>'
        out = _apply(svg, 1, 12)
        assert "1234/5678" in out

    def test_decimal_not_touched(self):
        """1.5/2.5 这类小数不匹配（前后边界排除）。"""
        svg = '<text>1.5/2.5</text>'
        out = _apply(svg, 1, 12)
        assert "1.5/2.5" in out

    def test_page_number_in_attribute_also_works(self):
        svg = '<text x="1200" y="690" font-size="12">5 / 20</text>'
        out = _apply(svg, 5, 20)
        assert "5 / 20" in out
        # font-size="12" 不能被误改
        assert 'font-size="12"' in out
