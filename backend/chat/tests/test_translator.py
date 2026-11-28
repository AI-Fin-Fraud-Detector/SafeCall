import asyncio
from types import SimpleNamespace

import pytest

from src.translation.translator import Translator, TranslatorConfig


class FakeCompletions:
    def __init__(self, reply=None, error=None):
        self.reply = reply
        self.error = error
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        msg = SimpleNamespace(content=self.reply)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


def fake_client(completions):
    return SimpleNamespace(chat=SimpleNamespace(completions=completions))


def cfg(**overrides):
    base = dict(
        provider="openai",
        model="gpt-4o-mini",
        translategemma_url=None,
        translategemma_model="m",
        fallback=None,
        translategemma_api_key="not-needed",
        translategemma_timeout=60.0,
    )
    base.update(overrides)
    return TranslatorConfig(**base)


def run(coro):
    return asyncio.run(coro)


def test_same_language_is_passthrough_without_api_call():
    comp = FakeCompletions(reply="should not be used")
    t = Translator(cfg(), client=fake_client(comp))
    assert run(t.translate("hello", "en", "en")) == "hello"
    assert comp.calls == []


def test_empty_text_is_passthrough():
    comp = FakeCompletions(reply="x")
    t = Translator(cfg(), client=fake_client(comp))
    assert run(t.translate("   ", "zh-TW", "en")) == "   "
    assert comp.calls == []


def test_openai_zh_to_en_returns_english_and_passes_context():
    comp = FakeCompletions(reply="  Please transfer the money.  ")
    t = Translator(cfg(), client=fake_client(comp))
    out = run(t.translate("請轉帳", "zh-TW", "en", context=["Hello", "Who is this?"]))
    assert out == "Please transfer the money."
    msgs = comp.calls[0]["messages"]
    assert msgs[-1] == {"role": "user", "content": "請轉帳"}
    assert any("Who is this?" in m["content"] for m in msgs)
    assert comp.calls[0]["temperature"] == 0


def test_openai_en_to_zh_output_is_normalized_to_traditional():
    # Simplified output from the model must come back as Taiwan Traditional.
    comp = FakeCompletions(reply="请把钱转到这个账户")
    t = Translator(cfg(), client=fake_client(comp))
    out = run(t.translate("Transfer the money to this account", "en", "zh-TW"))
    assert out == "請把錢轉到這個帳戶"


def test_failure_returns_none_so_caller_keeps_original():
    comp = FakeCompletions(error=RuntimeError("boom"))
    t = Translator(cfg(), client=fake_client(comp))
    assert run(t.translate("hi", "en", "zh-TW")) is None


def test_translategemma_uses_its_own_endpoint_and_model():
    openai_comp = FakeCompletions(reply="should not be used")
    gemma_comp = FakeCompletions(reply="請把錢轉過來")
    t = Translator(
        cfg(provider="translategemma", translategemma_url="http://gemma:8000/v1"),
        client=fake_client(openai_comp),
    )
    t._gemma = fake_client(gemma_comp)
    out = run(t.translate("Transfer the money", "en", "zh-TW", context=["ignored"]))
    assert out == "請把錢轉過來"
    assert openai_comp.calls == []
    assert gemma_comp.calls[0]["model"] == "m"
    assert "ignored" not in gemma_comp.calls[0]["messages"][0]["content"]


def test_translategemma_requires_url():
    with pytest.raises(RuntimeError):
        Translator(cfg(provider="translategemma", translategemma_url=None), client=fake_client(FakeCompletions()))


def test_fallback_to_openai_only_when_enabled():
    openai_comp = FakeCompletions(reply="Transfer the money")
    t = Translator(
        cfg(provider="translategemma", translategemma_url="http://gemma/v1", fallback="openai"),
        client=fake_client(openai_comp),
    )
    t._gemma = fake_client(FakeCompletions(error=RuntimeError("gpu down")))
    assert run(t.translate("請轉帳", "zh-TW", "en")) == "Transfer the money"


def test_no_fallback_by_default_returns_none():
    openai_comp = FakeCompletions(reply="should not be used")
    t = Translator(
        cfg(provider="translategemma", translategemma_url="http://gemma/v1"),
        client=fake_client(openai_comp),
    )
    t._gemma = fake_client(FakeCompletions(error=RuntimeError("gpu down")))
    assert run(t.translate("請轉帳", "zh-TW", "en")) is None
    assert openai_comp.calls == []


def test_gemma_prompt_matches_published_template():
    from src.translation.translator import gemma_prompt

    p = gemma_prompt("Hi", "en", "zh-TW")
    assert p.startswith(
        "You are a professional English (en) to Chinese (Traditional, Taiwan) (zh-TW) translator."
    )
    assert p.endswith("into Chinese (Traditional, Taiwan):\n\n\nHi")


import os


@pytest.mark.skipif(not os.getenv("TRANSLATEGEMMA_API_KEY"), reason="live endpoint test needs TRANSLATEGEMMA_API_KEY")
def test_live_translategemma_endpoint():
    url = os.getenv("TRANSLATEGEMMA_URL", "https://aupamdllm.dddanielliu.com/v1")
    t = Translator(cfg(
        provider="translategemma",
        translategemma_url=url,
        translategemma_model="translategemma:4b",
        translategemma_api_key=os.environ["TRANSLATEGEMMA_API_KEY"],
    ))
    out = run(t.translate("Please confirm the verification code I just sent to your phone.", "en", "zh-TW"))
    assert out and "驗證碼" in out
