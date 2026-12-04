"""引擎级提示文案常量（从已删除的 `async_sub_agent` 模块提取）。

## 为什么单独成模块

`native/async_sub_agent.py` 曾是 wuwei 时代的异步子代理实现
（`AsyncSubAgentManager` / `AsyncSubAgent` / `AsyncTaskHandle`，约 250 行）。
wuwei 退役、改用 DeepAgents 的 `SubAgentMiddleware` 后，**这个类零引用**
（2026-12-04 逐行核对：全仓 `AsyncSubAgentManager` 只有定义处一处）。

但同一模块里的 `MAX_STEPS_LIMIT_MESSAGE` 仍被 `engine.py` 使用
（两处：达到 max_steps 时的合成回复 + 截断时的最终内容）。

处理方式：常量搬到本模块，`async_sub_agent.py` 整体删除 —— 而不是
"留着整个 276 行文件只为导出 5 行常量"。

## 单一来源

此前这个文案在 `factory.py` 与 `native/async_sub_agent.py` 各有一份，
且**文案不同**（factory 版无 `{max_steps}` 占位与修复指引）。
现在只有这一份，`engine.py` / `factory.py` / `agent_service.py` 全部从这里取。
"""
from __future__ import annotations

#: 达到 max_steps 上限时写进上下文的合成回复。
#:
#: 带 `{max_steps}` 占位：让模型知道具体上限是多少，而不是笼统说"达到限制"。
#: 带修复指引（提高 max_steps / 拆小任务）：模型下一轮可以据此调整策略。
MAX_STEPS_LIMIT_MESSAGE = (
    "任务未完成，已达到最大步骤限制（{max_steps} 步）。"
    "如需继续，请提高 max_steps 或把任务拆小。"
)

__all__ = ["MAX_STEPS_LIMIT_MESSAGE"]
