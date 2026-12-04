"""SVG 展示层净化（fail-closed 白名单）。

为什么要单独一个模块：同一份 SVG 有三条展示路径 ——

1. ``GET /api/v1/agent/ppt/preview/{id}``（端点在 agent.py）
2. ``GET /api/v1/published-items/{id}/thumbnail``（公开、无需登录）
3. 前端 ``prepare_svg_preview`` 落库的 preview_html

历史上只有第 1 条做了净化，另外两条把模型产出的 SVG 原样当
``image/svg+xml`` 返回或拼进 HTML —— 而 PPT 的"禁止 script"是提示词
约束，不是强制。任何用户发布一份首图带 ``<script>`` 的 PPT，把缩略图
链接发给别人，浏览器直接导航即在平台同源执行脚本（localStorage 里的
auth_token 可读）。

净化策略：lxml 解析后逐元素清洗，非白名单元素连带子树移除，属性必须
在白名单内且值不含 javascript:/vbscript:/data:text/html；解析失败时
退化成转义文本，绝不让不可信内容原样输出。
"""

from __future__ import annotations

# 允许的 SVG 元素（小写、去命名空间后的 local name）
SVG_ALLOWED_ELEMENTS: frozenset[str] = frozenset({
    "svg", "g", "path", "rect", "circle", "ellipse", "line", "polyline",
    "polygon", "text", "tspan", "defs", "title", "desc", "clippath", "mask",
    "lineargradient", "radialgradient", "stop", "pattern", "marker", "image",
    "use", "symbol", "textpath", "filter", "fegaussianblur", "feoffset",
    "femerge", "femergenode", "fecolormatrix", "feblend", "fecomposite",
})

# 允许的属性（小写 local name；href 单独按前缀判定）
SVG_ALLOWED_ATTRS: frozenset[str] = frozenset({
    "viewbox", "width", "height", "x", "y", "x1", "y1", "x2", "y2",
    "cx", "cy", "r", "rx", "ry", "d", "points", "transform", "fill",
    "stroke", "stroke-width", "stroke-linecap", "stroke-linejoin",
    "stroke-dasharray", "stroke-dashoffset", "opacity", "fill-opacity",
    "stroke-opacity", "font-family", "font-size", "font-weight",
    "font-style", "text-anchor", "dominant-baseline", "letter-spacing",
    "class", "id", "clip-path", "mask", "filter", "style", "href",
    "xmlns", "xmlns:xlink", "offset", "stop-color", "stop-opacity",
    "gradientunits", "marker-start", "marker-end", "marker-mid",
    "preserveaspectratio",
})

_DANGEROUS_VALUE_MARKERS = ("javascript:", "data:text/html", "vbscript:")

# 公开缩略图等直接作为 image/svg+xml 返回的场景，统一附带的响应头。
# `sandbox` 让浏览器把文档视为独立源（无法读平台存储）；
# `default-src 'none'` 禁止一切外部资源加载。
SVG_RESPONSE_CSP = "default-src 'none'; style-src 'unsafe-inline'; sandbox"


def sanitize_svg(svg: str) -> str:
    """白名单化 SVG，移除所有脚本/事件/危险 URL 向量。

    - 非白名单元素（script / foreignObject / animate / iframe …）连带子树移除；
    - 属性必须是白名单名，且值不得含 javascript:/data:text/html/vbscript:
      （HTML 实体编码在解析时已还原为原始字符，无法靠编码绕过）；
    - 解析失败时退化成纯文本（转义全部标签），绝不让不可信内容原样入 HTML。
    """
    if not svg or not svg.strip():
        return ""
    try:
        from lxml import etree

        root = etree.fromstring(
            svg.encode("utf-8"),
            parser=etree.XMLParser(resolve_entities=False),
        )
    except Exception:
        # 解析失败（非法 XML / 非 SVG）：直接放弃。
        # 曾经退化成"剥标签后的转义文本"，但那样会把 <script> 里的代码
        # 当成正文留在文档里 —— 不可执行却仍在对外输出不可信内容。
        # 展示层宁可空白，也不要一个来源不明的片段。
        return ""

    for element in list(root.iter()):
        tag = element.tag if isinstance(element.tag, str) else ""
        local = tag.rsplit("}", 1)[-1].lower()
        if local not in SVG_ALLOWED_ELEMENTS:
            parent = element.getparent()
            if parent is not None:
                parent.remove(element)
            continue
        for attr_name, value in list(element.attrib.items()):
            local_attr = attr_name.rsplit("}", 1)[-1].lower()
            is_href = local_attr == "href" or attr_name.endswith("}href")
            if not is_href and local_attr not in SVG_ALLOWED_ATTRS:
                del element.attrib[attr_name]
                continue
            lowered = str(value).lower().replace(" ", "")
            if any(marker in lowered for marker in _DANGEROUS_VALUE_MARKERS):
                del element.attrib[attr_name]

    try:
        return etree.tostring(root, encoding="unicode")
    except Exception:
        return ""
