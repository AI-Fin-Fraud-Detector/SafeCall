"""Text translation between English (model-facing) and Traditional Chinese (user-facing).

Provider is chosen by env var TRANSLATOR_PROVIDER:
  - "openai"         : OpenAI chat model (TRANSLATION_MODEL, default gpt-4o-mini)
  - "translategemma" : self-hosted TranslateGemma behind an OpenAI-compatible API
                       (TRANSLATEGEMMA_URL, TRANSLATEGEMMA_MODEL)

If a provider call fails, translate() returns None and the caller keeps the original
text. Set TRANSLATOR_FALLBACK=openai to retry once on OpenAI when the self-hosted
service fails (off by default, because it sends content to OpenAI).
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Literal, Optional, Sequence

from openai import AsyncOpenAI

from .zh_normalize import to_traditional

logger = logging.getLogger(__name__)

Lang = Literal["en", "zh-TW"]

_LANG_NAMES = {"en": "English", "zh-TW": "Traditional Chinese (Taiwan)"}

_OPENAI_SYSTEM = (
    "You are a precise translator. Translate the user's message from {src} to {tgt}. "
    "Preserve every number, amount, account number, phone number, verification code and "
    "personal name exactly. Keep the meaning of pressure tactics (urgency, threats, "
    "requests for money or codes) intact. Output only the translation, nothing else."
)


@dataclass
class TranslatorConfig:
    provider: str
    model: str
    translategemma_url: Optional[str]
    translategemma_model: str
    fallback: Optional[str]

    translategemma_api_key: str
    translategemma_timeout: float

    @classmethod
    def from_env(cls) -> "TranslatorConfig":
        return cls(
            provider=os.getenv("TRANSLATOR_PROVIDER", "translategemma").lower(),
            model=os.getenv("TRANSLATION_MODEL", "gpt-4o-mini"),
            # Access point on the LLM host (OpenAI-compatible, LiteLLM proxy).
            translategemma_url=os.getenv("TRANSLATEGEMMA_URL") or None,
            translategemma_model=os.getenv("TRANSLATEGEMMA_MODEL", "translategemma:4b"),
            fallback=(os.getenv("TRANSLATOR_FALLBACK") or "").lower() or None,
            translategemma_api_key=os.getenv("TRANSLATEGEMMA_API_KEY", "not-needed"),
            translategemma_timeout=float(os.getenv("TRANSLATEGEMMA_TIMEOUT", "60")),
        )


class Translator:
    def __init__(self, config: Optional[TranslatorConfig] = None, client: Optional[AsyncOpenAI] = None):
        self.config = config or TranslatorConfig.from_env()
        # Created lazily: a translategemma-only deployment must not need OPENAI_API_KEY.
        self._openai: Optional[AsyncOpenAI] = client
        self._gemma: Optional[AsyncOpenAI] = None
        if self.config.provider == "translategemma":
            if not self.config.translategemma_url:
                raise RuntimeError("TRANSLATOR_PROVIDER=translategemma requires TRANSLATEGEMMA_URL")
            self._gemma = AsyncOpenAI(
                base_url=self.config.translategemma_url,
                api_key=self.config.translategemma_api_key,
                timeout=self.config.translategemma_timeout,
                max_retries=1,
            )

    async def translate(
        self,
        text: str,
        src: Lang,
        tgt: Lang,
        context: Sequence[str] = (),
    ) -> Optional[str]:
        """Translate text. Returns None on failure (caller keeps the original text).

        `context` is the most recent earlier turns in the source language; it is only
        used by the OpenAI provider, which can use it to resolve pronouns and references.
        """
        if not text or not text.strip() or src == tgt:
            return text
        try:
            out = await self._call_provider(self.config.provider, text, src, tgt, context)
        except Exception as exc:  # network, quota, bad response, ...
            logger.warning("translation via %s failed: %s", self.config.provider, exc)
            out = None
            if self.config.provider == "translategemma" and self.config.fallback == "openai":
                try:
                    out = await self._call_provider("openai", text, src, tgt, context)
                except Exception as exc2:
                    logger.warning("translation fallback to openai failed: %s", exc2)
                    out = None
        if out is None:
            return None
        return to_traditional(out) if tgt == "zh-TW" else out

    async def _call_provider(self, provider, text, src, tgt, context) -> str:
        if provider == "openai":
            return await self._openai_translate(text, src, tgt, context)
        if provider == "translategemma":
            return await self._gemma_translate(text, src, tgt)
        raise ValueError(f"unknown TRANSLATOR_PROVIDER: {provider}")

    async def _openai_translate(self, text, src, tgt, context) -> str:
        if self._openai is None:
            self._openai = AsyncOpenAI()
        system = _OPENAI_SYSTEM.format(src=_LANG_NAMES[src], tgt=_LANG_NAMES[tgt])
        messages = [{"role": "system", "content": system}]
        if context:
            messages.append({
                "role": "user",
                "content": "Earlier turns, for context only (do not translate them):\n" + "\n".join(context),
            })
        messages.append({"role": "user", "content": text})
        resp = await self._openai.chat.completions.create(
            model=self.config.model,
            messages=messages,
            temperature=0,
        )
        return (resp.choices[0].message.content or "").strip()

    async def _gemma_translate(self, text, src, tgt) -> str:
        # TranslateGemma is a plain translation model: no system prompt and no context.
        # The prompt template is the one published on the Ollama model page
        # (ollama.com/library/translategemma): one user message, two blank lines before the text.
        prompt = gemma_prompt(text, src, tgt)
        resp = await self._gemma.chat.completions.create(
            model=self.config.translategemma_model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0,
        )
        return (resp.choices[0].message.content or "").strip()


_GEMMA_LANG = {
    "en": ("English", "en"),
    "zh-TW": ("Chinese (Traditional, Taiwan)", "zh-TW"),
}


def gemma_prompt(text: str, src: Lang, tgt: Lang) -> str:
    s_name, s_code = _GEMMA_LANG[src]
    t_name, t_code = _GEMMA_LANG[tgt]
    return (
        f"You are a professional {s_name} ({s_code}) to {t_name} ({t_code}) translator. "
        f"Your goal is to accurately convey the meaning and nuances of the original {s_name} text "
        f"while adhering to {t_name} grammar, vocabulary, and cultural sensitivities. "
        f"Produce only the {t_name} translation, without any additional explanations or commentary.\n\n"
        f"Please translate the following {s_name} text into {t_name}:\n\n\n{text}"
    )
