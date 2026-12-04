"""按**运行时实际注册的工具**生成能力边界说明，注入 system prompt。

**为什么不能写死在提示词里**：管理员随时可能在「智能体配置」里给任意智能体
开/关工具。写死的「你没有 PPT 工具」一旦被管理员打开就是假话 ——
模型会拒绝本该能做的事；反过来，写死的「你可以做 PPT」在工具被关掉后
会让模型去调用不存在的工具，用户看到一串 `ToolNotFound` 红卡片
（2026-11-16 真实故障：通用助手里说「改一下风格」，模型调
read_slide / load_skill / save_slides_batch 全部失败）。

**本模块的职责**：拿最终注册表里的工具名集合，推导出
1. 用户能在这个智能体里完成哪些任务类型（有工具支撑的）；
2. 哪些任务类型当前**没有**工具支撑 —— 明确告知用户去切换智能体，
   而不是让模型硬调一个不存在的工具名。

判断「某能力是否具备」用的是**工具名组的交集**，不是模式名：
所以管理员给通用助手开了 read_slide，它就会正确显示「可以读幻灯片」。

**能力清单的来源（§8.10，2026-12-04 改造）**：此前 `_CAPABILITIES` 是
手写的 6 类，只覆盖 PPT / 网站 / 部署 / 表格 / 文档 / 邮件 ——
完全不知道 `analyze_data`、知识库检索、生图、MCP 工具。管理员新加一个
工具，这份清单不会自动知道，模型也就不会被告知「你可以做这件事」。

现在改为**从 `TOOL_CATALOG` 自动派生**：catalog 里每个条目都带 `label`
（如「文件工具」「知识库检索」），运行时按「注册表里有哪些工具」查出
对应的 label 列表。新增工具只要在 catalog 里登记，提示词自动跟上。

只有**「该切换哪个智能体」**这部分仍然手写（`_CAPABILITY_AGENT`）——
因为「哪个智能体拥有某能力」是产品配置，无法从工具名推导。
"""
from __future__ import annotations

#: 各能力对应的、带该能力的内置智能体（用于「请切换到 X」的建议）。
#:
#: 这部分**保持手写**：哪个智能体拥有某能力是产品配置，无法从工具名推导。
#: key 用能力的人类可读名，value 是 `_MODE_LABEL` 里的智能体名。
_CAPABILITY_AGENT: dict[str, str] = {
    "生成/修改 PPT 幻灯片": "PPT 设计师",
    "生成网站": "网站工程师",
    "部署网站": "网站工程师",
    "编辑电子表格": "办公助手",
    "编辑文档": "办公助手",
    "收发邮件": "邮箱助手",
}

#: 用于「切换建议」的能力 → 工具名（仅这几类需要提示去别的智能体）。
#:
#: 为什么保留：`_CAPABILITY_AGENT` 的建议需要知道「这个能力由哪些工具支撑」
#: 才能判断当前智能体是否具备。这份映射只服务于**缺失提示**，
#: 不用于「你可以做什么」的完整清单（后者从 catalog 派生）。
_HINTED_CAPABILITIES: dict[str, tuple[str, ...]] = {
    "生成/修改 PPT 幻灯片": (
        "save_slide",
        "save_slides_batch",
        "read_slide",
        "batch_edit_slides",
    ),
    "生成网站": ("build_website", "copy_template"),
    "部署网站": ("deploy_website",),
    "编辑电子表格": ("create_workbook", "set_range", "build_sheet"),
    "编辑文档": ("create_document", "set_document_text", "build_document"),
    "收发邮件": ("email",),
}

#: 不值得写进「你可以做什么」的通用工具（计算/时间/文件读写）。
#: 它们每个智能体都有，列出来只是噪声。
_NOISE_TOOLS: frozenset[str] = frozenset(
    {"calc", "time", "file", "file_to_md", "skill", "decision"}
)


def _labels_from_catalog(registered: set[str]) -> list[str]:
    """按 catalog 把「已注册工具名」翻成人类可读的能力标签。

    过滤规则：
    - 工具不在 catalog 里 → 跳过（无 label 可用）
    - 工具在 `_NOISE_TOOLS` 里 → 跳过（每个智能体都有，列出来是噪声）
    - label 去重（多个工具可能共用一个 label，如「新建文档」/「读取文档」）

    **子工具也能解析**（2026-12-04）：`search_knowledge_base` /
    `list_email_folders` / `save_memory` 这些是**独立注册的工具名**，
    但在 catalog 里是父条目（`knowledge` / `email` / `memory`）的
    `sub_tools` 成员。此前只查顶层 → 这些工具全部解析不出 label，
    能力清单漏掉「知识库检索」「收发邮件」「记忆管理」等大类。
    现在先查顶层，查不到再扫一遍所有父条目的 `sub_tools`。

    catalog 读取失败（导入异常）时返回空列表 —— 提示词生成不该因为
    配置模块问题而中断整轮对话。
    """
    try:
        from app.services.tool_config_service import TOOL_CATALOG
    except Exception:  # noqa: BLE001
        return []

    # 子工具名 → 父条目索引（预建一次，O(子工具总数) 而非 O(工具数 × 条目数)）
    sub_to_parent: dict[str, dict] = {}
    for entry in TOOL_CATALOG.values():
        if not isinstance(entry, dict):
            continue
        subs = entry.get("sub_tools")
        if not isinstance(subs, dict):
            continue
        for sub_name in subs:
            # 先注册的优先（避免后一个父条目覆盖）
            sub_to_parent.setdefault(sub_name, entry)

    labels: list[str] = []
    seen: set[str] = set()
    for tool_name in sorted(registered):
        if tool_name in _NOISE_TOOLS:
            continue
        entry = TOOL_CATALOG.get(tool_name)
        if not isinstance(entry, dict):
            # 顶层没有 → 可能是某个父条目的子工具
            entry = sub_to_parent.get(tool_name)
        if not isinstance(entry, dict):
            continue
        label = entry.get("label")
        if not isinstance(label, str) or not label.strip():
            continue
        # 去掉「工具」后缀，读起来更自然（"文件工具" → "文件"）
        clean = label.strip()
        if clean.endswith("工具") and len(clean) > 2:
            clean = clean[:-2]
        if clean in seen:
            continue
        seen.add(clean)
        labels.append(clean)
    return labels

#: 模式 → 人类可读的名称（注入文案里用）
_MODE_LABEL: dict[str, str] = {
    "general": "通用助手",
    "ppt": "PPT 设计师",
    "website": "网站工程师",
    "office": "办公助手",
    "email": "邮箱助手",
    "bigdata": "大数据运维",
}


def _has_any(registered: set[str], tools: tuple[str, ...]) -> bool:
    return any(t in registered for t in tools)


def build_capability_hint(*, registry_tool_names: set[str], response_mode: str) -> str:
    """生成能力边界段落；没有可说的内容时返回空串。

    ``registry_tool_names`` 必须是**白名单裁剪之后**的最终集合 —— 用原始
    注册表会把「模式注册了但被 profile 关掉」的工具也算进来，得出的
    「你能做 X」又是假话。
    """
    if not registry_tool_names:
        return ""

    # 「你可以做什么」：从 catalog 自动派生（§8.10）
    available: list[str] = _labels_from_catalog(registry_tool_names)

    # 「你缺什么、该切换到哪」：仍需手写映射（产品配置，无法从工具名推导）
    missing: list[tuple[str, str]] = []  # (能力, 建议切换的智能体)

    for capability, tools in _HINTED_CAPABILITIES.items():
        if _has_any(registry_tool_names, tools):
            continue
        agent = _CAPABILITY_AGENT.get(capability)
        # 自己的能力不提示「去切换」（本模式不做这件事是正常的，
        # 例如邮箱助手不需要提示它不能生成 PPT）
        if agent and response_mode not in _modes_owning(capability):
            missing.append((capability, agent))

    if not available and not missing:
        return ""

    mode_label = _MODE_LABEL.get(response_mode, response_mode)
    lines = [f"## 能力边界（当前智能体：{mode_label}）", ""]

    if available:
        # catalog 派生出的标签可能较多（管理员可以开很多工具），
        # 全部列出会让提示词膨胀。截断到 20 个并注明"等"。
        shown = available[:20]
        suffix = "等" if len(available) > 20 else ""
        lines.append("你当前**可以**完成：" + "、".join(shown) + suffix + "。")

    if missing:
        lines.append("")
        lines.append(
            "以下任务你**当前没有对应工具**（不要尝试调用不存在的工具名，"
            "那只会产生 ToolNotFound 失败卡片）："
        )
        # 同一智能体的多条能力合并成一行
        by_agent: dict[str, list[str]] = {}
        for capability, agent in missing:
            by_agent.setdefault(agent, []).append(capability)
        for agent, caps in by_agent.items():
            lines.append(f"- {'、'.join(caps)} → 请用户在输入框左侧切换到「{agent}」")

    lines.append("")
    lines.append(
        "工具清单以你上下文的 tools 定义为准（管理员的配置随时可能变化）。"
        "用户要求的能力不在其中时，**直接说明并给出切换建议**，"
        "不要假装已经完成，也不要说「我已经读到了第 N 页」。"
    )
    return "\n".join(lines)


def _modes_owning(capability: str) -> set[str]:
    """哪些模式天然拥有该能力（这些模式下不该提示「去切换」）。"""
    agent = _CAPABILITY_AGENT.get(capability)
    if not agent:
        return set()
    return {mode for mode, label in _MODE_LABEL.items() if label == agent}
