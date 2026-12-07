"""A2UI 消息构造器（后端侧）。

智能体不直接吐裸 JSON —— 那既容易格式错，也没法复用。这里提供一组
Python 辅助函数，把「要展示什么」翻译成 A2UI v0.9 的声明式消息。

设计要点：

- **邻接表模型**：A2UI 的组件是扁平列表，父子通过 ``id`` 引用
  （``children: ["a", "b"]``），不是嵌套结构。这正好适合流式生成 ——
  可以先发一批组件，再补一批。
- **只用 basic catalog 的 18 个组件**：Text / Column / Row / Card /
  Button / TextField / CheckBox / ChoicePicker / Slider / Divider /
  List / Tabs / Modal / Image / Icon / Video / AudioPlayer / DateTimeInput。
  不开放自定义组件，避免渲染层被模型随意扩张。
- **数据与结构分离**：``updateDataModel`` 只改数据，组件树不动。
  表单类界面改值时不重建整棵树。
"""

from __future__ import annotations

import uuid
from typing import Any

CATALOG_ID = "https://a2ui.org/specification/v0_9/catalogs/basic/catalog.json"
PROTOCOL_VERSION = "v0.9"

#: 展示模式（**应用层扩展**，不属于 A2UI v0.9 协议本身）。
#:
#: A2UI 协议只规定「画什么」，不规定「画在哪」。ChatGPT 那种体验需要
#: 三种不同容器：
#:
#: - ``inline``：消息气泡内嵌（默认）。适合 2–4 张卡的小结。
#: - ``carousel``：横向滑动卡片流。适合 4–8 项并列候选（方案对比、商品列表）。
#:   超出屏幕时用户左右滑，而不是把消息拉得很长。
#: - ``fullscreen``：占满侧栏/整屏。适合复杂表单、仪表盘、多标签页界面。
#: - ``pip``：右下角悬浮小窗。适合「生成过程中持续可见」的进度/预览面板。
#:
#: 前端按 ``display`` 字段选容器；不认识的值退化为 ``inline``
#: （向前兼容：后端加新模式不会让旧前端白屏）。
DISPLAY_MODES: frozenset[str] = frozenset({"inline", "carousel", "fullscreen", "pip"})
DEFAULT_DISPLAY_MODE = "inline"


def normalize_display_mode(mode: Any) -> str:
    """归一化展示模式；非法值回退 ``inline``（不报错，向前兼容）。

    接受任意类型：模型可能传 ``None`` / 数字 / 大小写混写。
    这类输入不该抛异常 —— 一个写错的展示模式不值得让整次工具调用失败。
    """
    if not isinstance(mode, str):
        return DEFAULT_DISPLAY_MODE
    value = mode.strip().lower()
    return value if value in DISPLAY_MODES else DEFAULT_DISPLAY_MODE


# 组件白名单的单一来源在 catalog.py —— 那里同时给 prompt 用的紧凑目录
# 和结构校验。builder 只引用，不重复定义（避免两处白名单漂移）。
from app.services.a2ui.catalog import (
    A2uiValidationError,
    ALLOWED_COMPONENTS,  # noqa: F401 —— 对外再导出（builder.ALLOWED_COMPONENTS 是契约面）
    extract_initial_data,  # noqa: F401
    normalize_components,
    validate_components,
)


class A2uiBuildError(ValueError):
    """构造 A2UI 消息时的参数错误（面向开发者，不是用户操作问题）。"""


def new_surface_id(prefix: str = "s") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def create_surface(
    surface_id: str,
    *,
    send_data_model: bool = True,
    display: str | None = None,
) -> dict[str, Any]:
    """创建 surface。一个 surface = 一块独立渲染区域。

    ``display`` 是**应用层扩展**（不属于 A2UI v0.9 协议）：
    ``inline`` / ``carousel`` / ``fullscreen`` / ``pip``。

    放在 ``createSurface`` 里而不是另发一条消息，理由：
    - surface 是「一块渲染区域」，展示模式是这块区域的属性，语义贴合
    - 与 surface 生命周期一致（销毁时模式一起消失，不会留下孤儿状态）
    - A2UI 渲染器按协议只读 `surfaceId` / `catalogId` / `sendDataModel`，
      未知字段被忽略 —— 加了也不影响标准渲染
    """
    payload: dict[str, Any] = {
        "surfaceId": surface_id,
        "catalogId": CATALOG_ID,
        "sendDataModel": send_data_model,
    }
    mode = normalize_display_mode(display)
    if mode != DEFAULT_DISPLAY_MODE:
        # 默认值不下发：旧前端不认识该字段，少发一个字段少一分兼容风险
        payload["display"] = mode
    return {
        "version": PROTOCOL_VERSION,
        "createSurface": payload,
    }


def update_components(surface_id: str, components: list[dict[str, Any]]) -> dict[str, Any]:
    """下发/更新组件。``components`` 是邻接表列表（含 id 与 component 字段）。"""
    # 先做字段名修补：模型常把 Tabs 的 title/content 写成 label/child，
    # 渲染端会整块报 Validation failed。修补是确定性的，优先于报错。
    components = normalize_components(components)
    # 完整校验：组件名 / id 唯一 / 必填字段 / 悬空引用 / 环。
    # 校验失败转成 A2uiBuildError，让调用方只需捕获一种异常。
    try:
        validate_components(components)
    except A2uiValidationError as exc:
        raise A2uiBuildError(str(exc)) from exc
    return {
        "version": PROTOCOL_VERSION,
        "updateComponents": {"surfaceId": surface_id, "components": components},
    }


def update_data_model(surface_id: str, value: Any, path: str | None = None) -> dict[str, Any]:
    """更新数据模型。不传 path 表示整棵替换。"""
    payload: dict[str, Any] = {"surfaceId": surface_id, "value": value}
    if path:
        payload["path"] = path
    return {"version": PROTOCOL_VERSION, "updateDataModel": payload}


# ---------------------------------------------------------------------------
# 常用组合：把常见需求拼成完整消息序列
# ---------------------------------------------------------------------------


def _text(cid: str, text: Any, *, variant: str | None = None) -> dict[str, Any]:
    comp: dict[str, Any] = {"id": cid, "component": "Text", "text": text}
    if variant:
        comp["variant"] = variant
    return comp


def _markdown_to_components(body: str, *, prefix: str = "b") -> list[dict[str, Any]]:
    """把 Markdown 正文拆成多个 A2UI Text 组件。

    为什么不能整块塞进一个 Text：Text 组件不解析 Markdown，整段传进去用户
    看到的是 `**加粗** | 表格 | ---` 这种原始符号（线上实测：模型把整篇分析
    压成一行喂给 render_ui，界面上全是星号和竖线）。

    这里做**最小结构还原**，够读就行：
    - `## 标题` → Text(variant=h3)
    - `- 项` / `1. 项` → 逐条 Text（带项目符号），避免挤成一坨
    - `| a | b |` 连续行 → 每行一条 Text，用「 · 」分隔（A2UI 无表格组件）
    - 其余非空行 → Text(body)
    - 行内 `**x**` / `` `x` `` 去掉标记只留文字（Text 不支持富文本）
    """
    import re as _re

    def strip_inline(text: str) -> str:
        text = _re.sub(r"\*\*(.+?)\*\*", r"\1", text)
        text = _re.sub(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"\1", text)
        text = _re.sub(r"`([^`]+)`", r"\1", text)
        return text.strip()

    comps: list[dict[str, Any]] = []
    idx = 0
    lines = (body or "").split("\n")
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        # 标题
        m = _re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if m:
            level = len(m.group(1))
            variant = "h2" if level <= 2 else "h3" if level == 3 else "h4"
            comps.append(_text(f"{prefix}{idx}", strip_inline(m.group(2)), variant=variant))
            idx += 1
            i += 1
            continue
        # 表格块：连续以 | 开头的行
        if stripped.startswith("|"):
            rows: list[str] = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                row = lines[i].strip()
                # 丢掉 |---|:--:| 分隔行
                if not _re.fullmatch(r"\|[\s:|-]+\|?", row):
                    cells = [c.strip() for c in row.strip("|").split("|")]
                    rows.append(" · ".join(c for c in cells if c))
                i += 1
            for row in rows:
                if row:
                    comps.append(_text(f"{prefix}{idx}", strip_inline(row)))
                    idx += 1
            continue
        # 列表项
        m = _re.match(r"^(?:[-*+]|\d+\.)\s+(.*)$", stripped)
        if m:
            comps.append(_text(f"{prefix}{idx}", f"• {strip_inline(m.group(1))}"))
            idx += 1
            i += 1
            continue
        # 普通段落
        comps.append(_text(f"{prefix}{idx}", strip_inline(stripped)))
        idx += 1
        i += 1
    return comps


def simple_page(
    title: str,
    body: Any,
    *,
    surface_id: str | None = None,
    display: str | None = None,
) -> list[dict[str, Any]]:
    """一屏「标题 + 正文」—— 最常用的展示形态。

    返回完整消息序列，可直接放进 SSE 的 ``a2ui`` 事件。
    ``display`` 见 `DISPLAY_MODES`。
    """
    sid = surface_id or new_surface_id("page")
    # 正文按 Markdown 结构拆成多个 Text 组件（Text 不解析 Markdown，
    # 整块塞进去会把 `**` / `|` 原样显示给用户）
    body_comps = _markdown_to_components(body if isinstance(body, str) else str(body))
    components: list[dict[str, Any]] = [
        {"id": "root", "component": "Column", "children": ["title", *[c["id"] for c in body_comps]]},
        _text("title", title, variant="h2"),
        *body_comps,
    ]
    return [
        create_surface(sid, display=display),
        update_components(sid, components),
    ]


def form_page(
    title: str,
    fields: list[dict[str, Any]],
    *,
    submit_label: str = "提交",
    surface_id: str | None = None,
    display: str | None = None,
) -> list[dict[str, Any]]:
    """表单页：标题 + N 个输入项 + 提交按钮。

    ``fields`` 每项形如::

        {"id": "name", "label": "姓名", "type": "text", "required": True}
        {"id": "level", "label": "级别", "type": "choice", "options": ["A", "B"]}
        {"id": "agree", "label": "同意", "type": "check"}

    数据与组件分离：初始值走 updateDataModel，改值不需要重建组件树。
    """
    sid = surface_id or new_surface_id("form")
    children: list[str] = ["title"]
    components: list[dict[str, Any]] = [_text("title", title, variant="h2")]
    initial: dict[str, Any] = {}

    for field in fields:
        fid = str(field.get("id") or "").strip()
        if not fid:
            raise A2uiBuildError("表单字段缺少 id")
        label = str(field.get("label") or fid)
        ftype = str(field.get("type") or "text")

        label_id = f"{fid}-label"
        components.append(_text(label_id, label))
        children.append(label_id)

        if ftype == "choice":
            options = list(field.get("options") or [])
            components.append({
                "id": fid,
                "component": "ChoicePicker",
                "options": [{"label": str(o), "value": str(o)} for o in options],
                "value": {"path": f"/{fid}"},
            })
            initial[fid] = field.get("default") or (str(options[0]) if options else "")
        elif ftype == "check":
            components.append({
                "id": fid,
                "component": "CheckBox",
                "label": label,
                "checked": {"path": f"/{fid}"},
            })
            initial[fid] = bool(field.get("default", False))
        elif ftype == "slider":
            components.append({
                "id": fid,
                "component": "Slider",
                "min": field.get("min", 0),
                "max": field.get("max", 100),
                "value": {"path": f"/{fid}"},
            })
            initial[fid] = field.get("default", 0)
        else:
            components.append({
                "id": fid,
                "component": "TextField",
                "label": label,
                "value": {"path": f"/{fid}"},
                "required": bool(field.get("required", False)),
            })
            initial[fid] = str(field.get("default") or "")

        children.append(fid)

    components.append({
        "id": "submit-label",
        "component": "Text",
        "text": submit_label,
    })
    components.append({
        "id": "submit",
        "component": "Button",
        "child": "submit-label",
        "action": {"name": "submit_form"},
    })
    children.append("submit")

    components.insert(0, {"id": "root", "component": "Column", "children": children})

    return [
        create_surface(sid, display=display),
        update_components(sid, components),
        update_data_model(sid, initial),
    ]
