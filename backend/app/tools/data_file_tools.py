"""数据文件读取工具：把工作区里的 Excel/CSV/JSON 直接读成分析用数据。

背景：此前模型分析上传的 Excel/CSV 只能走 file_to_md（markitdown）——
它会把表格转成 Markdown 文本，数值精度/公式/多工作表都可能丢，模型还得
再把它当文本转回来，步骤多且易错。这里提供受控的服务端读取：
- 路径限制在会话工作区内（rel_path），不让模型读宿主任意文件；
- 输出是 JSON 数组或 CSV 文本，可直接喂给 analyze_data / analyze_with_pandas；
- 不执行模型代码、不写文件，纯读取。
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Any

from app.core.data_path import enforce_session_workspace
from app.services.agent.native.tool_registry import ToolRegistry

_MAX_ROWS = 5000
_MAX_CHARS = 14_000  # 引擎工具输出上限 20k，留余量避免被静默截断


def _safe_path(path: str, workspace: str = ".") -> Path:
    root = enforce_session_workspace(workspace)
    target = (root / path).resolve()
    if target != root and root not in target.parents:
        raise ValueError(f"路径必须位于会话工作区内: {path}")
    return target


def _rows_to_result(rows: list[list[Any]], fmt: str) -> tuple[str, int]:
    if not rows:
        return "[]", 0
    header = [str(c) if c is not None else "" for c in rows[0]]
    data_rows = rows[1:]
    if fmt == "json":
        records = []
        for row in data_rows:
            record: dict[str, Any] = {}
            for i, key in enumerate(header):
                value = row[i] if i < len(row) else None
                if hasattr(value, "item"):  # numpy scalar
                    try:
                        value = value.item()
                    except Exception:
                        value = str(value)
                record[key] = value
            records.append(record)
        out = json.dumps(records, ensure_ascii=False, default=str)
    else:
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(header)
        for row in data_rows:
            writer.writerow([("" if c is None else c) for c in row])
        out = buf.getvalue()
    return out[:_MAX_CHARS], len(data_rows)


def register_data_file_tools(registry: ToolRegistry) -> None:
    @registry.tool(display_name="读取数据文件", side_effect=False)
    def load_data_file(path: str, fmt: str = "json", sheet: str = "") -> str:
        """把会话工作区里的 Excel/CSV/JSON 数据文件读成可直接分析的文本。

        比 file_to_md 更适合数值数据：保留数值类型与精度、不做 Markdown 渲染。
        读到的文本可直接传给 analyze_data 或 analyze_with_pandas 的 data 参数。

        参数:
          path: 会话工作区内的相对路径，如 ``uploads/data_1000_rows.xlsx``
                （上传文件在确认消息里显示的就是这个路径）。
          fmt: 输出格式，``json``（JSON 数组，推荐）或 ``csv``（CSV 文本）。
          sheet: Excel 工作表名，留空取第一个工作表；CSV 忽略。

        返回:
          数据文本 + 行数/列数等元信息。最多返回 5000 行。
        """
        try:
            target = _safe_path(path)
            if not target.is_file():
                return f"读取失败：文件不存在或不在会话工作区内：{path}"
            ext = target.suffix.lower()
            rows: list[list[Any]] = []
            sheet_info = ""
            if ext in (".xlsx", ".xlsm"):
                from openpyxl import load_workbook

                wb = load_workbook(target, data_only=True, read_only=True)
                try:
                    ws = wb[sheet] if sheet and sheet in wb.sheetnames else wb.worksheets[0]
                    sheet_info = f"工作表：{ws.title}；所有工作表：{', '.join(wb.sheetnames)}"
                    for row in ws.iter_rows(max_row=_MAX_ROWS + 1, values_only=True):
                        rows.append(list(row))
                finally:
                    wb.close()
            elif ext == ".csv":
                # 常见编码兜底：utf-8-sig / utf-8 / gb18030
                raw = target.read_bytes()[:5_000_000]
                text = ""
                for enc in ("utf-8-sig", "utf-8", "gb18030"):
                    try:
                        text = raw.decode(enc)
                        break
                    except UnicodeDecodeError:
                        continue
                if not text:
                    return "读取失败：CSV 编码无法识别（utf-8/gb18030 均失败）"
                for row in csv.reader(io.StringIO(text)):
                    rows.append(row)
                    if len(rows) > _MAX_ROWS:
                        break
            elif ext == ".json":
                data = json.loads(target.read_text(encoding="utf-8")[:5_000_000])
                if isinstance(data, list) and data and isinstance(data[0], dict):
                    header = list(data[0].keys())
                    rows = [header] + [[item.get(k) for k in header] for item in data[:_MAX_ROWS]]
                elif isinstance(data, dict):
                    rows = [["key", "value"]] + [[k, v] for k, v in list(data.items())[:_MAX_ROWS]]
                else:
                    return "读取失败：JSON 需要是对象数组或对象"
            else:
                return f"读取失败：不支持的数据格式 {ext}（支持 xlsx/xlsm/csv/json；其它文档请用 file_to_md）"

            body, count = _rows_to_result(rows, fmt if fmt in ("json", "csv") else "json")
            total_rows = count
            clipped = False
            # 引擎会把工具输出截断到 20k 字符（且**不会告诉模型**）——
            # 直接返回全量会让模型误以为只读到一部分、甚至判断"环境缺 Excel
            # 加载器"（线上实测：1000 行被截到 164 行）。这里主动控制长度并
            # 明确告知截断，同时给出拿全量的正确做法。
            if len(body) > _MAX_CHARS:
                body = body[:_MAX_CHARS]
                clipped = True
                # 尽力在最后一个完整记录处收尾，避免半条 JSON 让解析失败
                cut = max(body.rfind("}, {"), body.rfind("\n"))
                if cut > _MAX_CHARS * 0.5:
                    body = body[: cut + (1 if body[cut] == "\n" else 1)]
                shown = body.count('"}, {') + 1 if fmt == "json" else max(1, body.count("\n") - 1)
            else:
                shown = total_rows
            meta = {
                "path": path,
                "format": fmt,
                "rows": total_rows,
                "columns": len(rows[0]) if rows else 0,
                "sheet": sheet_info,
                "truncated": clipped or total_rows >= _MAX_ROWS,
                "rows_in_payload": shown,
            }
            payload: dict[str, Any] = {"meta": meta, "data": body}
            if clipped:
                payload["how_to_get_all"] = (
                    f"文件共 {total_rows} 行，本次只返回了约 {shown} 行（工具输出有长度上限，"
                    "不是环境缺加载器）。要分析全量：把 data 留空、改用 "
                    "analyze_with_pandas 并把文件路径作为 data 传入也可以，"
                    "或先用 analyze_data 做聚合统计（它接受同样的数据但输出更短）。"
                    "需要逐行明细时请分批读取（sheet 参数指定工作表，或按业务维度先聚合）。"
                )
            return json.dumps(payload, ensure_ascii=False)
        except Exception as exc:  # noqa: BLE001
            return f"读取失败：{exc}"
