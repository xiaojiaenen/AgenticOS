"""把中文生图提示词翻成英文（给中文理解弱的模型兜底）。

背景（2026-12-08 实测）：
SiliconFlow 的 ``Kwai-Kolors/Kolors`` 对中文 prompt 理解很差 ——
「郑州格力15周年宣传海报，电影级体积光，浅景深，居中对称构图」
生成出来是一张**老人肖像**，与需求完全无关；同一模型换成英文
prompt（Gree AC 15th anniversary poster, cinematic lighting…）
就正确生成了空调产品海报。

所以对这类模型，先把中文描述翻成英文再送上游。翻译用平台自己的
fast LLM（管理员已配置），失败则退回原文 —— 宁可用原文也不要阻塞生图。
"""

from __future__ import annotations

import logging
import re

logger = logging.getLogger("agent.prompt_translate")

# 只有这些模型需要翻译（中文理解弱）。新增时在这里登记。
_NEEDS_ENGLISH_HINT = (
    "kolors",
    "stable-diffusion",
    "sdxl",
    "flux",
)

_SYSTEM = (
    "You translate Chinese image descriptions into a single English text-to-image prompt.\n"
    "Rules:\n"
    "1. Keep every concrete detail: brand names, numbers, objects, colors, "
    "composition, lighting, style.\n"
    "2. **Expand brand names into what the brand actually sells.** Image models do "
    "not know Chinese brands. For example '格力' is an air-conditioner maker, so "
    "'格力15周年海报' must become 'Gree air conditioner 15th anniversary poster, "
    "featuring a modern air conditioning unit as the hero product'. Without the "
    "product category the model draws an unrelated portrait.\n"
    "3. State the subject explicitly and say it is the hero/centrepiece of the image.\n"
    "4. Do not invent extra scene elements beyond clarifying the subject.\n"
    "5. Output ONLY the English prompt — no quotes, no explanation, no prefix."
)


def model_needs_english(model: str) -> bool:
    low = (model or "").lower()
    return any(k in low for k in _NEEDS_ENGLISH_HINT)


def _looks_chinese(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text or ""))


async def to_english_prompt(prompt: str, *, model: str = "") -> str:
    """中文 prompt → 英文 prompt。不需要翻译或失败时原样返回。

    ``NativeLLMGateway.generate`` 是**异步**接口、吃 ``BaseMessage`` 列表，
    不是 LangChain 的 ``invoke``。
    """
    if not prompt or not _looks_chinese(prompt):
        return prompt
    if model and not model_needs_english(model):
        return prompt
    try:
        from app.services.agent.native.types import BaseMessage
        from app.services.llm_factory import build_llm

        llm = build_llm(role="fast", max_tokens=400, timeout=30)
        resp = await llm.generate(
            [
                BaseMessage(role="system", content=_SYSTEM),
                BaseMessage(role="user", content=prompt),
            ]
        )
        text = getattr(resp, "content", None) or ""
        text = (text or "").strip().strip('"').strip("'").strip()
        # 只接受 ASCII 为主的输出（防止模型回一段中文解释）
        if text and not _looks_chinese(text):
            logger.info("生图 prompt 已英文化（model=%s）", model or "-")
            return text
        logger.warning("生图 prompt 翻译结果不可用，回退原文：%s", (text or "")[:80])
        return prompt
    except Exception:  # noqa: BLE001 —— 翻译失败不能阻塞生图
        logger.warning("生图 prompt 翻译失败，回退原文", exc_info=True)
        return prompt
