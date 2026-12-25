# AgenticOS

## Register
product

## Purpose
AgenticOS 是一个通用 AI Agent 平台，提供多模式 AI 聊天（通用/PPT/网站/邮件）、可配置 Agent Profile、本地技能存储、HITL 审批工作流和管理后台。目标用户是需要 AI 助手的个人和团队。

## Users
- 主要用户：需要 AI 辅助工作的知识工作者
- 管理员：管理用户、Agent、技能和系统配置
- 上下文：日常工作流中的对话式交互，非一次性访问

## Brand Personality
- 专业但不冰冷
- 高效但不急促
- 智能但不炫耀

## Anti-References
- 不要像 ChatGPT 的纯白极简
- 不要像 Notion 的过度装饰
- 不要像企业软件的沉闷灰色

## Design Principles
1. 内容优先：对话内容是核心，UI 不应喧宾夺主
2. 深度感：OLED 暗色 + 微妙光晕营造科技深度
3. 克制装饰：每一个视觉元素都必须有功能性理由
4. 一致性：统一的 Token 系统贯穿所有页面

## Desktop client exception
- `desktop/gpui-client`（Codex 风格 GPUI 桌面端）采用浅色原生基调：浅灰单列侧栏 + 白色主区 + 大量留白，克制无光晕；品牌色 `#2b87c2` 仅用于主 CTA。
- 全局 OLED 暗色原则仍适用于 Web 与生成内容（PPT/站点）；桌面工作台以 Codex 的原生工具观感为准。

## Accessibility
- WCAG AA 对比度
- prefers-reduced-motion 支持
- 键盘导航完整
- 屏幕阅读器兼容
