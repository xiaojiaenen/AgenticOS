"""回归：只读判定必须与 TOOL_CATALOG 一致（§8.5）。

背景：`is_read_only_tool` 曾经只有一份 40+ 项手写白名单
（`READ_ONLY_TOOLS` / `READ_ONLY_SUB_TOOLS`），每加一个工具就要手改一次：
漏加 → 退回"要审批"（安全但啰嗦）；归类写错方向 → 越权。

现在主判定改为从 `TOOL_CATALOG` 的 `approval_scope` 推导，手写白名单
退化为兜底。本测试锁住两条：

1. **推导结果必须正确**（只读的判只读、写类判非只读）
2. **白名单不能与 catalog 矛盾**（矛盾说明有人改了一处忘了另一处）

**为什么不能改成读 `tool.execution.side_effect`**（方案 §8.5 的建议）：
实测 **75 个工具没有声明 `side_effect`，只有 5 个声明了**，而
`ToolExecutionPolicy.side_effect` 默认值是 `False` —— 改成「side_effect
is False 即只读」会把那 75 个全部误判为只读，**跳过审批**。
这是方案的一处纠偏。
"""
from __future__ import annotations

import pytest

from app.services.approval_policy import (
    READ_ONLY_SUB_TOOLS,
    READ_ONLY_TOOLS,
    is_read_only_tool,
)
from app.services.tool_config_service import TOOL_CATALOG


class TestReadOnlyVerdicts:
    @pytest.mark.parametrize(
        "tool,args",
        [
            ("calc", None),
            ("time", None),
            ("read_slide", None),
            ("read_text_file", None),
            ("list_files", None),
            ("analyze_data", None),
        ],
    )
    def test_readonly_tools_pass(self, tool, args):
        assert is_read_only_tool(tool, args) is True

    @pytest.mark.parametrize(
        "tool,args",
        [
            ("write_text_file", None),
            ("delete_file", None),
            ("save_slide", None),
            ("save_slides_batch", None),
            ("run_python_script", None),
        ],
    )
    def test_write_tools_require_approval(self, tool, args):
        assert is_read_only_tool(tool, args) is False

    def test_sub_tool_granularity(self):
        """同一工具的不同子操作要能分别判定。"""
        assert is_read_only_tool("file", {"action": "read_text_file"}) is True
        assert is_read_only_tool("file", {"action": "write_text_file"}) is False
        assert is_read_only_tool("email", {"action": "list_emails"}) is True
        assert is_read_only_tool("email", {"action": "send_email"}) is False

    def test_unknown_tool_fails_closed(self):
        """未知工具默认要审批（fail-closed）。"""
        assert is_read_only_tool("totally_unknown_tool_xyz", None) is False


class TestWhitelistConsistency:
    def test_readonly_whitelist_tools_are_readonly_by_catalog(self):
        """白名单里的**单一子工具**工具，catalog 推导也必须认为只读。

        为什么排除多子工具复合工具：`memory` / `skill` / `get_image_info`
        的 catalog 条目里确实有写子操作（`delete_memory` /
        `run_skill_python_script`），白名单里的工具名代表"**默认子操作**
        只读"，不是"整个工具所有子操作都只读"。这类工具由 arguments
        的 action 决定具体判定，无参数时的保守结果（要审批）是正确的。
        """
        # 显式豁免：这些工具虽在白名单里，但 catalog 出于**安全理由**
        # 把它们的子操作留在审批名单里，不参与一致性检查。
        SECURITY_EXEMPT = {
            # 从用户提供的外部 URL 读取 → SSRF 入口，必须逐次确认
            # （test_ssrf_egress.py::test_get_image_info_approval_in_catalog）
            "get_image_info",
        }
        mismatches = []
        for tool in sorted(READ_ONLY_TOOLS):
            if tool in SECURITY_EXEMPT:
                continue
            entry = TOOL_CATALOG.get(tool)
            if not isinstance(entry, dict):
                continue  # catalog 里没有 → 纯靠白名单兜底，跳过
            sub_tools = entry.get("sub_tools") or {}
            # 只检查单一子工具的工具（语义无歧义）
            if len(sub_tools) != 1:
                continue
            if not is_read_only_tool(tool, None):
                mismatches.append(tool)
        assert mismatches == [], (
            f"白名单标为只读但 catalog 判定为写：{mismatches}"
        )

    def test_multi_sub_tool_requires_explicit_action(self):
        """多子工具复合工具在无参数时必须保守（要审批）。"""
        for tool in ("memory", "skill"):
            entry = TOOL_CATALOG.get(tool) or {}
            if len(entry.get("sub_tools") or {}) > 1:
                assert is_read_only_tool(tool, None) is False, (
                    f"{tool} 无参数时不该判为只读 —— 无法确定用户要执行哪个子操作"
                )

    def test_no_write_tool_in_readonly_sub_tools(self):
        """只读子操作名单里不能出现明显的写操作名。"""
        write_markers = ("write", "delete", "create", "update", "send", "remove", "save")
        offenders = [
            s for s in READ_ONLY_SUB_TOOLS if any(m in s.lower() for m in write_markers)
        ]
        assert offenders == [], f"只读子操作名单里有写操作：{offenders}"

    def test_catalog_approval_scope_covers_write_tools(self):
        """`approval_scope` 里列出的子操作必须判为"需要审批"。

        这是 `approval_scope` 的定义（「需要审批的子工具名单」，与 `file`
        条目的注释一致）。若某条失败，说明 catalog 把只读子操作误列进了
        审批名单 —— 后果是每次调用都弹审批。
        """
        bad = []
        for name, entry in TOOL_CATALOG.items():
            scope = entry.get("approval_scope") or []
            for sub in scope:
                # 用子操作名调一次：应该判为"需要审批"
                if is_read_only_tool(name, {"action": sub}):
                    bad.append(f"{name}:{sub}")
        assert bad == [], (
            f"approval_scope 里的子操作被判成只读（catalog 数据或判定逻辑矛盾）：{bad}"
        )


class TestSideEffectMetadataNotUsed:
    def test_side_effect_not_used_as_authority(self):
        """源码级：只读判定不能依赖 `side_effect`（默认 False 会误判）。"""
        from pathlib import Path

        src = (
            Path(__file__).resolve().parents[1]
            / "app"
            / "services"
            / "approval_policy.py"
        ).read_text(encoding="utf-8")
        code = "\n".join(
            line for line in src.splitlines() if not line.lstrip().startswith("#")
        )
        assert "side_effect" not in code, (
            "只读判定改用了 side_effect —— 75 个工具没声明该字段，"
            "默认 False 会把它们全部误判为只读"
        )
