"""生成式 UI 的**呈现策略**（写进 system prompt）。

## 为什么需要这个模块

A2UI 管道本身已经完整（后端 4 个工具 + 18 个组件 + 前端 `A2uiRenderer`
+ SSE `a2ui` 事件 + 落库 `metadata.a2ui`），但 **`catalog_prompt()` 从未被
调用过** —— 模型完全不知道这套工具存在，所以永远不调用它们。

结果就是"管道通了但不发生"：用户问"对比这三个方案"，模型输出三段
Markdown 段落，而不是三张并排卡片。

## 设计原则（借鉴 ChatGPT 的做法）

**给模型选择规则，而不是堆禁令。**

本项目的提示词历史上习惯写"不要输出 X"，那只会让模型畏手畏脚。
这里改成一张**内容特征 → 呈现形式**的对照表：模型拿到具体判据，
自己判断该用哪种。

## 边界

- 只描述**呈现形式的选择**，不描述组件 API（那是 `catalog_prompt()` 的事）
- 不强制：短回答、纯叙述、代码解释仍然走 Markdown
- 卡片约束（最多 2 个主动作、无嵌套滚动）写在这里，因为它们影响
  模型怎么组织内容，而不是组件怎么渲染
"""
from __future__ import annotations

#: 呈现形式选择策略（注入 system prompt 的正文）
PRESENTATION_STRATEGY = """## 呈现形式选择

根据内容特征选择最合适的呈现形式，不要一律输出 Markdown 段落。

| 内容特征 | 呈现形式 | 怎么做 |
|---|---|---|
| 纯叙述、解释、推理、代码讲解 | Markdown 文本 | 直接输出，不调工具 |
| 2–4 项结构化对比（参数、方案、选项、候选） | **卡片组** | `render_ui`，每项一个 card |
| 待用户填写的表单（≥3 个字段） | **表单卡片** | `form_page` |
| 分步流程、清单勾选、多轮收集 | **交互卡片** | `render_ui`，带 checkbox / input |
| 数值趋势、分布、占比 | **图表** | `render_chart`（不要用卡片画图） |
| 单个数值、状态、标签 | **行内文本** | 加粗或行内代码，不要为一项数据开卡片 |
| 长文档、报告、说明 | Markdown 文本 | 直接输出 |

判断口诀：**内容有结构就用结构，没有结构就用文字。**
一张卡片只讲一件事；能一行说清的事不要开卡片。

### 卡片版式约束

生成卡片时必须遵守：

- **最多 2 个主动作按钮**（主/次）。第三个动作改用文字说明。
- **不要嵌套滚动**：卡片内容本身不超过一屏，超出就拆成多张或改文字。
- **不要深层导航**：卡片内不做"点进去还有一层"。需要多层的场景用页面。
- **标题 ≤ 12 字，正文 ≤ 3 行**。更长的内容用 Markdown 段落。
- 卡片之间用 `gap` 自然分隔，不要塞分隔线或装饰性图标。

### 什么时候**不**用卡片

- 只有 1 项内容（用一段话说）
- 内容是连贯的推理或叙事（卡片会切断阅读流）
- 用户明确要求"详细说明""写成文档"
- 内容超过 5 项且需要逐项细读（用编号列表）

"""


def build_presentation_strategy(*, a2ui_available: bool, chart_available: bool) -> str:
    """按**运行时实际可用的工具**生成呈现策略。

    Args:
        a2ui_available: 注册表里是否有 A2UI 工具（`render_ui` 等）。
            管理员可以关掉它们 —— 关掉后还在提示词里说"你可以用卡片"
            就是假话，模型会去调不存在的工具（`ToolNotFound` 红卡片）。
        chart_available: 是否有 `render_chart`。

    Returns:
        要注入 system prompt 的段落；两个都不可用时返回空串。
    """
    if not a2ui_available and not chart_available:
        return ""

    text = PRESENTATION_STRATEGY

    # 按可用性裁剪表格行，避免提到不存在的工具
    if not a2ui_available:
        text = _drop_table_rows(
            text, ("卡片组", "表单卡片", "交互卡片")
        )
        text = _drop_section(text, "### 卡片版式约束")
        text = _drop_section(text, "### 什么时候**不**用卡片")

    if not chart_available:
        text = _drop_table_rows(text, ("图表",))

    # 全部裁剪后可能只剩标题 —— 那就整体不注入
    if "|" not in text.split("判断口诀")[0]:
        return ""
    return text


def _drop_table_rows(text: str, keywords: tuple[str, ...]) -> str:
    """删掉表格中包含任一关键词的行。"""
    out = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("|") and any(k in stripped for k in keywords):
            continue
        out.append(line)
    return "\n".join(out)


def _drop_section(text: str, heading: str) -> str:
    """删掉从 `heading` 开始到下一个同级/更高级标题之前的内容。"""
    lines = text.splitlines()
    out: list[str] = []
    skipping = False
    level = heading.count("#")
    for line in lines:
        if line.strip() == heading.strip():
            skipping = True
            continue
        if skipping:
            stripped = line.strip()
            if stripped.startswith("#"):
                this_level = len(stripped) - len(stripped.lstrip("#"))
                if this_level <= level:
                    skipping = False
            if skipping:
                continue
        out.append(line)
    return "\n".join(out)


__all__ = ["PRESENTATION_STRATEGY", "build_presentation_strategy"]
