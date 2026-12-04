"""工具审批模式（会话级三档）。

背景
----
此前只有「按工具勾选是否需要审批」，导致两难：全都要确认 → 啰嗦，
要���都放开 → 危险。借鉴 Open WebUI 的三档设计：

- ``ask``（默认，维持旧行为）：被标记需审批的工具逐次询问
- ``auto``：**只读工具自动放行**，写/执行类仍逐次确认
- ``full``：全部自动放行（仅管理员可用）

只读判定是**保守白名单**：未列入的一律视为"需要审批"，
新增工具在未被显式归类前默认走最严格路径。
"""

from __future__ import annotations

APPROVAL_MODES = ("ask", "auto", "full")
DEFAULT_APPROVAL_MODE = "ask"

# 只读工具：只读取/查询，不改变系统状态
READ_ONLY_TOOLS: frozenset[str] = frozenset({
    # 基础计算与时间
    "time", "calc", "get_now", "count",
    # 检索类
    "knowledge", "memory", "file_to_md",
    # 知识库/记忆的只读子工具（这些是**独立注册**的工具名，
    # 不是 knowledge/memory + action 的形态，所以必须列在这里）
    "list_knowledge_bases", "search_knowledge_base", "read_wiki_page",
    "search_memory", "list_memory_scenarios", "get_user_persona",
    # 文件只读操作（同样是独立注册的工具名）
    "read_text_file", "list_files",
    # 幻灯片只读操作
    "read_slide", "read_notes", "check_ppt_progress", "check_svg_quality",
    "calc_chart_positions", "analyze_template",
    # PPT 规划类工具：只把设计参数/页面规划写进会话内存供后续生成使用，
    # 不改变外部系统状态。此前每次都要 HITL 审批，超时被拒后模型反复重试
    # （实测 3 次 ×120s，烧掉 46 万 input token），导致真正写 SVG 时资源耗尽
    # → 0 页。用户确认已由 submit_slide_plan 内部的 user_decision 实现。
    "submit_spec_lock", "submit_slide_plan",
    # 图片/图标检索
    "search_images", "get_image_info", "search_icons", "list_icons",
    # 技能说明加载（只读）
    "skill",
    # 数据分析：产出结果给用户看，不落盘
    "analyze_data",
})

# 只读子操作（粒度更细的工具：file / email）
READ_ONLY_SUB_TOOLS: frozenset[str] = frozenset({
    "read_text_file",
    "list_files",
    # 邮件侧只读动作
    "list_email_folders", "list_emails", "read_email", "search_emails",
})


def normalize_approval_mode(mode: str | None) -> str:
    """归一化审批模式，非法值回退到默认 ask。"""
    value = (mode or "").strip().lower()
    return value if value in APPROVAL_MODES else DEFAULT_APPROVAL_MODE


def is_read_only_tool(tool_name: str, arguments: dict | None = None) -> bool:
    """判断一次工具调用是否只读。

    细粒度工具（file / email）按 ``action`` 参数判断子操作；
    其余按工具名白名单判断。
    """
    # **catalog 优先，白名单兜底**（§8.5，2026-12-04 修正）。
    #
    # 此前是白名单先 return True —— 于是任何被列进 READ_ONLY_TOOLS 的工具
    # 都**绕过**了 catalog 里的 approval_scope 声明。实测后果：
    # `memory` 的 `delete_memory`（删除记忆）在 catalog 里明确列在
    # approval_scope 中，却因为 `"memory"` 在白名单里而被判成只读，
    # 删记忆不需要审批 —— 这是真实的越权路径。
    #
    # 现在：能由 catalog 判定的，一律以 catalog 为准（那里是声明式、
    # 有测试覆盖的唯一事实源）；catalog 判不了（返回 None）才退回白名单。
    verdict = _catalog_read_only_verdict(tool_name, arguments)
    if verdict is not None:
        return verdict

    if tool_name in READ_ONLY_TOOLS:
        return True

    if arguments and isinstance(arguments, dict):
        action = arguments.get("action") or arguments.get("operation")
        if isinstance(action, str) and action.strip().lower() in READ_ONLY_SUB_TOOLS:
            return True

    return False


def _catalog_read_only_verdict(tool_name: str, arguments: dict | None) -> bool | None:
    """按 TOOL_CATALOG 的 approval_scope 判断是否只读。

    返回 None 表示"catalog 里没有该工具，无法判定"（调用方退回白名单）。

    惰性 import：approval_policy 被 factory / tools_adapter / 端点多处引用，
    在模块顶部引入 tool_config_service 会拖慢冷启动并增加循环依赖风险。
    """
    try:
        from app.services.tool_config_service import TOOL_CATALOG
    except Exception:  # noqa: BLE001
        return None

    entry = TOOL_CATALOG.get(tool_name)
    if not isinstance(entry, dict):
        return None
    scope = entry.get("approval_scope")
    if not isinstance(scope, (list, tuple, set)):
        return None
    sub_tools = entry.get("sub_tools")
    # 关键：catalog 里**自动生成的默认条目** approval_scope=[] 且 sub_tools={}
    # （如 save_slide / write_text_file / delete_file —— 这些独立注册的写工具
    # 由自身的 execution.requires_approval 控制审批，catalog 没为它们声明
    # 细粒度 scope）。这种空条目**不代表只读**，必须退回白名单判断，
    # 否则写工具会被误判为只读、跳过审批。
    # 只有"显式声明过 sub_tools"的复合工具（如 file / calc）才用 scope 推导。
    if not scope and not sub_tools:
        return None
    scope_set = {str(s) for s in scope}
    if not scope_set:
        # 有 sub_tools 但没声明任何需审批的子工具 → 整个工具只读
        return True

    # 子操作名：优先取参数里的 action/operation，其次工具名本身
    action = None
    if isinstance(arguments, dict):
        for key in ("action", "operation", "mode"):
            value = arguments.get(key)
            if isinstance(value, str) and value.strip():
                action = value.strip().lower()
                break
    if action is None:
        # 单子工具的工具（calc → calculate）：用 sub_tools 的唯一键
        if isinstance(sub_tools, dict) and len(sub_tools) == 1:
            action = next(iter(sub_tools)).lower()
        else:
            # 无法确定子操作 → 保守：按"可能写到 approval_scope 里"处理
            return False
    return action not in {s.lower() for s in scope_set}
