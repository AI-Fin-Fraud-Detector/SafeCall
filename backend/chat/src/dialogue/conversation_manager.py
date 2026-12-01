import asyncio
import logging
from typing import Dict, List, Optional

from ..db_manager.database import (
    add_message as db_add_message,  # Alias to avoid name conflict
)
from ..db_manager.database import (
    create_conversation as db_create_conversation,  # Alias to avoid name conflict
)
from ..llm_pipeline import SYSTEM_PROMPT, LLMPipeline
from ..translation import Translator, to_traditional

logger = logging.getLogger(__name__)

# How many earlier turns (English) are shown to the translator for pronoun/reference context.
TRANSLATION_CONTEXT_TURNS = 6


def _recent_turns(history: List[Dict[str, str]]) -> List[str]:
    turns = [m["content"] for m in history if m["role"] in ("user", "assistant")]
    return turns[-TRANSLATION_CONTEXT_TURNS:]


async def handle_chat_message(
    user_id: str,
    prompt: str,
    llm_pipeline: LLMPipeline,
    generate_lock: asyncio.Lock,
    conversation: dict | None = None,
    language_mode: str = "en",
    translator: Optional[Translator] = None,
) -> Dict[str, str]:
    """Run one chat turn.

    In ``zh-TW`` mode the user's Chinese prompt is translated to English before it
    reaches the LLM, and the English reply is translated back to Traditional Chinese.
    The database ``content`` column always holds English (what the LLM reads); the
    Chinese text is stored in ``content_zh``.

    If a translation fails, the English-side text is still stored and the reply falls
    back to English (``response_is_translated`` is False).
    """
    conversation_id: str
    messages_history: List[Dict[str, str]]

    if conversation:
        conversation_id = conversation["conversation_id"]
        messages_history = conversation["messages"]

    else:
        conversation_id = await db_create_conversation(user_id)
        messages_history = [{"role": "system", "content": SYSTEM_PROMPT}]

    zh_mode = language_mode == "zh-TW" and translator is not None
    context = _recent_turns(messages_history)

    if zh_mode:
        prompt_zh = to_traditional(prompt)
        prompt_en = await translator.translate(prompt_zh, "zh-TW", "en", context=context)
        if prompt_en is None:
            logger.warning("zh->en translation failed; sending Chinese prompt to the LLM")
            prompt_en = prompt_zh
        await db_add_message(
            conversation_id, "user", prompt_en, content_zh=prompt_zh, source_lang="zh-TW"
        )
        llm_prompt = prompt_en
    else:
        await db_add_message(conversation_id, "user", prompt)
        llm_prompt = prompt

    messages_history.append({"role": "user", "content": llm_prompt})

    async with generate_lock:
        assistant_en = await asyncio.to_thread(
            llm_pipeline.generate, messages_history
        )

    assistant_zh: Optional[str] = None
    response_is_translated = False
    if zh_mode:
        assistant_zh = await translator.translate(assistant_en, "en", "zh-TW")
        if assistant_zh is None:
            logger.warning("en->zh translation failed; returning English reply")
        else:
            response_is_translated = True

    assistant_message_id = await db_add_message(
        conversation_id,
        "assistant",
        assistant_en,
        content_zh=assistant_zh,
        source_lang="en" if zh_mode else None,
    )

    return {
        "response": assistant_zh if response_is_translated else assistant_en,
        "response_en": assistant_en,
        "response_is_translated": response_is_translated,
        "conversation_id": conversation_id,
        "message_id": assistant_message_id,
        "language_mode": language_mode if zh_mode else "en",
    }
