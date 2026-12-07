"""通用文件预览渲染（HTML 片段）：供作品库短链页与会话产物预览共用。

只处理「浏览器不能原生显示」但服务端能解析的格式：
- xlsx：openpyxl 读前 200 行 × 30 列，输出 HTML 表格（多工作表分区）
- docx：python-docx 读段落（标题层级按 style 粗体化）
- csv：标准库 csv → HTML 表格
- md/txt/json：<pre> 纯文本
其余返回空字符串，调用方回退到下载卡片。

样式由调用方页面注入（class 前缀 pv-），这里只出语义结构，无脚本。
"""

from __future__ import annotations

import csv
import html
import io
from pathlib import Path


def _escape(value: object) -> str:
    return html.escape("" if value is None else str(value))


def _table_html(rows: list[list[object]], *, max_rows: int = 200, max_cols: int = 30) -> str:
    out = ["<table class='pv-table'>"]
    for row in rows[:max_rows]:
        cells = []
        for value in row[:max_cols]:
            cells.append(f"<td>{_escape(value)}</td>")
        out.append("<tr>" + "".join(cells) + "</tr>")
    out.append("</table>")
    return "".join(out)


def _xlsx_html(path: Path) -> str:
    from openpyxl import load_workbook

    wb = load_workbook(path, data_only=True, read_only=True)
    sections: list[str] = []
    try:
        for ws in wb.worksheets[:8]:
            rows = []
            max_row = min(ws.max_row or 0, 200)
            max_col = min(ws.max_column or 0, 30)
            for row in ws.iter_rows(min_row=1, max_row=max_row, max_col=max_col, values_only=True):
                rows.append(list(row))
            sections.append(
                f"<section class='pv-sheet'><h2>{_escape(ws.title)}</h2>{_table_html(rows)}</section>"
            )
    finally:
        wb.close()
    return "<div class='pv-sheets'>" + "".join(sections) + "</div>" if sections else ""


def _docx_html(path: Path) -> str:
    from docx import Document

    doc = Document(str(path))
    parts: list[str] = []
    for para in doc.paragraphs[:400]:
        text = (para.text or "").strip()
        if not text:
            continue
        style = (para.style.name or "").lower() if para.style is not None else ""
        if "heading 1" in style or style == "title":
            parts.append(f"<h1>{_escape(text)}</h1>")
        elif "heading 2" in style:
            parts.append(f"<h2>{_escape(text)}</h2>")
        elif "heading" in style:
            parts.append(f"<h3>{_escape(text)}</h3>")
        else:
            parts.append(f"<p>{_escape(text)}</p>")
    return "".join(parts)


def _csv_html(path: Path) -> str:
    raw = path.read_bytes()[:2_000_000]
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        return ""
    rows = list(csv.reader(io.StringIO(text)))
    return _table_html(rows)


def render_file_preview_html(path: Path, *, title: str = "") -> str:
    """返回 HTML 片段；不支持/解析失败返回空串。"""
    try:
        if not path.is_file():
            return ""
        ext = path.suffix.lower()
        if ext == ".xlsx":
            body = _xlsx_html(path)
        elif ext == ".docx":
            body = _docx_html(path)
        elif ext == ".csv":
            body = _csv_html(path)
        elif ext in (".md", ".txt", ".json", ".log", ".py", ".js", ".css", ".xml", ".yaml", ".yml"):
            text = path.read_text(encoding="utf-8", errors="replace")[:200_000]
            body = f"<pre class='pv-pre'>{html.escape(text)}</pre>"
        else:
            body = ""
        return body or ""
    except Exception:  # noqa: BLE001 —— 预览失败不影响下载
        return ""


PREVIEW_CSS = """
.pv-sheets { display: flex; flex-direction: column; gap: 24px; }
.pv-sheet h2 { font-size: 15px; margin: 0 0 10px; color: #52525b; font-weight: 600; }
.pv-table { border-collapse: collapse; width: 100%; font-size: 13px; }
.pv-table td { border: 1px solid #e4e4e7; padding: 6px 10px; color: #18181b; background: #fff; }
.pv-table tr:first-child td { background: #f4f4f5; font-weight: 600; }
.pv-pre { white-space: pre-wrap; word-break: break-word; font-size: 13px; line-height: 1.7; color: #18181b; background: #fff; border: 1px solid #e4e4e7; border-radius: 10px; padding: 16px; }
.pv-doc h1 { font-size: 22px; margin: 18px 0 10px; }
.pv-doc h2 { font-size: 18px; margin: 16px 0 8px; }
.pv-doc h3 { font-size: 15px; margin: 14px 0 6px; }
.pv-doc p { font-size: 14px; line-height: 1.8; margin: 6px 0; color: #27272a; }
"""
