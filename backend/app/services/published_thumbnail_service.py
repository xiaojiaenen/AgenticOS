"""文件型作品缩略图：文档截图 / 表格网格 SVG。

PPT 的缩略图直接从 deck_json 取第一页 SVG（见 published_items 端点），
本模块负责另外两类：

- **文档**：导出物是自包含 HTML，用 Playwright 截首屏存 WebP
  （与网站封面共用 ``capture_cover_to``，file:// 也能截）。
- **表格**：从 Univer 快照直接画一张 SVG 网格 —— 不需要浏览器，
  毫秒级，首行做表头样式，截取前若干行列。

存储：``data/published-covers/{doc,sheet}-<item_id>.<webp|svg>``。
生成时机：审批通过物化时 + 作品库加载时自愈（历史数据 / 重启丢任务）。
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from app.core.data_path import DATA_DIR

_logger = logging.getLogger("published.thumbnails")

THUMB_DIR = DATA_DIR / "published-covers"

# 自愈去重：本进程内已尝试过的 item_id（失败不反复重试）
_attempted: set[int] = set()


def _dir() -> Path:
    THUMB_DIR.mkdir(parents=True, exist_ok=True)
    return THUMB_DIR


def doc_cover_path(item_id: int) -> Path:
    return THUMB_DIR / f"doc-{item_id}.webp"


def doc_cover_file(item_id: int) -> Path | None:
    """文档封面实际文件（WebP 优先，Pillow 缺失时回退 PNG）。"""
    webp = doc_cover_path(item_id)
    if webp.is_file():
        return webp
    png = webp.with_suffix(".png")
    return png if png.is_file() else None


def sheet_thumb_path(item_id: int) -> Path:
    return THUMB_DIR / f"sheet-{item_id}.svg"


async def capture_document_thumbnail(item_id: int, html_path: Path) -> bool:
    """文档导出 HTML → 首屏截图（后台任务，失败只记日志）。"""
    from app.services.website_cover_service import capture_cover_to

    try:
        uri = html_path.resolve().as_uri()
    except (OSError, ValueError):
        return False
    return await capture_cover_to(doc_cover_path(item_id), uri)


# ── 表格：快照 → SVG 网格 ────────────────────────────────────────────────

_MAX_ROWS = 14
_MAX_COLS = 6
_ROW_H = 32
_HEADER_H = 40
_TOP = 64
_MARGIN_X = 24
_WIDTH = 960
_COL_W = (_WIDTH - _MARGIN_X * 2) // _MAX_COLS
_HEIGHT = _TOP + _HEADER_H + _ROW_H * _MAX_ROWS + 16


def _cell_text(cell: Any) -> str:
    """Univer 单元格 → 可显示文本（截断）。"""
    if not isinstance(cell, dict):
        return ""
    content = cell.get("content") or {}
    value = content.get("v")
    if value is None:
        value = content.get("f")
        if value is not None:
            value = f"={value}"
    if value is None:
        return ""
    if isinstance(value, float):
        text = f"{value:.2f}".rstrip("0").rstrip(".")
    else:
        text = str(value)
    text = text.replace("\n", " ")
    # 中文字宽约等于两倍：按显示宽度截断，避免溢出色块
    limit = 18
    width = 0
    out = []
    for ch in text:
        width += 2 if ord(ch) > 0x2E80 else 1
        if width > limit:
            out.append("…")
            break
        out.append(ch)
    return "".join(out)


def _esc(text: str) -> str:
    from xml.sax.saxutils import escape

    return escape(text)


def build_sheet_svg(snapshot: dict[str, Any], title: str = "") -> str:
    """从 Univer 快照画一张表格缩略图（第一个工作表的前 14×6 个单元格）。"""
    sheets = snapshot.get("sheets") or {}
    order = snapshot.get("sheetOrder") or list(sheets.keys())
    sheet = sheets.get(order[0]) if order else None
    rows = (sheet or {}).get("cellData") or []
    sheet_name = (sheet or {}).get("name") or "Sheet1"

    # 列数按实际数据收敛（最多 6 列），避免右侧大片空白
    max_cols = 0
    for row in rows[:_MAX_ROWS]:
        if isinstance(row, list):
            for idx, cell in enumerate(row[:_MAX_COLS]):
                if _cell_text(cell):
                    max_cols = max(max_cols, idx + 1)
    max_cols = max(max_cols, 1)
    col_w = (_WIDTH - _MARGIN_X * 2) // max_cols

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{_WIDTH}" height="{_HEIGHT}" '
        f'viewBox="0 0 {_WIDTH} {_HEIGHT}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="{_MARGIN_X}" y="34" font-family="Inter, Noto Sans SC, sans-serif" '
        f'font-size="16" font-weight="600" fill="#18181b">{_esc(title or sheet_name)}</text>',
        f'<text x="{_WIDTH - _MARGIN_X}" y="34" text-anchor="end" '
        f'font-family="Inter, Noto Sans SC, sans-serif" font-size="12" fill="#71717a">'
        f"{_esc(sheet_name)}</text>",
    ]

    # 表头（第一行）
    header = rows[0] if rows and isinstance(rows[0], list) else []
    y = _TOP
    parts.append(
        f'<rect x="{_MARGIN_X}" y="{y}" width="{col_w * max_cols}" height="{_HEADER_H}" '
        'fill="#f4f4f5" stroke="#e4e4e7"/>'
    )
    for c in range(max_cols):
        cell = header[c] if c < len(header) else None
        text = _cell_text(cell) or chr(ord("A") + c)
        parts.append(
            f'<line x1="{_MARGIN_X + c * col_w}" y1="{y}" x2="{_MARGIN_X + c * col_w}" '
            f'y2="{y + _HEADER_H}" stroke="#e4e4e7"/>'
        )
        parts.append(
            f'<text x="{_MARGIN_X + c * col_w + 10}" y="{y + 26}" '
            f'font-family="Inter, Noto Sans SC, sans-serif" font-size="12" '
            f'font-weight="600" fill="#52525b">{_esc(text)}</text>'
        )

    # 数据行
    for r in range(1, min(len(rows), _MAX_ROWS + 1)):
        row = rows[r] if isinstance(rows[r], list) else []
        ry = y + _HEADER_H + (r - 1) * _ROW_H
        for c in range(max_cols):
            cell = row[c] if c < len(row) else None
            text = _cell_text(cell)
            fill = "#ffffff" if r % 2 else "#fafafa"
            parts.append(
                f'<rect x="{_MARGIN_X + c * col_w}" y="{ry}" width="{col_w}" height="{_ROW_H}" '
                f'fill="{fill}" stroke="#e4e4e7"/>'
            )
            if text:
                parts.append(
                    f'<text x="{_MARGIN_X + c * col_w + 10}" y="{ry + 21}" '
                    f'font-family="Inter, Noto Sans SC, sans-serif" font-size="12" '
                    f'fill="#18181b">{_esc(text)}</text>'
                )

    # 行号列（左侧淡灰数字，增强"表格"观感）
    for r in range(1, min(len(rows), _MAX_ROWS + 1)):
        ry = y + _HEADER_H + (r - 1) * _ROW_H
        parts.append(
            f'<text x="{_MARGIN_X - 8}" y="{ry + 21}" text-anchor="end" '
            f'font-family="Inter, Noto Sans SC, sans-serif" font-size="10" '
            f'fill="#a1a1aa">{r}</text>'
        )

    if not rows:
        parts.append(
            f'<text x="{_WIDTH / 2}" y="{_HEIGHT / 2}" text-anchor="middle" '
            f'font-family="Inter, Noto Sans SC, sans-serif" font-size="14" fill="#a1a1aa">'
            "空表格</text>"
        )

    parts.append("</svg>")
    return "\n".join(parts)


def generate_sheet_thumbnail(
    item_id: int, snapshot: dict[str, Any], title: str = "",
) -> Path | None:
    """生成并落盘表格缩略图；失败返回 None（作品库回退占位图）。"""
    try:
        svg = build_sheet_svg(snapshot, title)
        path = sheet_thumb_path(item_id)
        _dir()
        path.write_text(svg, encoding="utf-8")
        return path
    except Exception:  # noqa: BLE001
        _logger.warning("表格缩略图生成失败: item=%s", item_id, exc_info=True)
        return None
