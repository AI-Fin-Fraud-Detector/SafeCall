import asyncio
from types import SimpleNamespace

import pytest

import src.dialogue.conversation_manager as cm
from src.translation import Translator, TranslatorConfig


class FakeTranslator(Translator):
    def __init__(self, table, fail=False):
        super().__init__(TranslatorConfig(
            provider="openai", model="m", translategemma_url=None, translategemma_model="m",
            fallback=None, translategemma_api_key="x", translategemma_timeout=5,
        ), client=SimpleNamespace())
        self.table = table
        self.fail = fail
        self.calls = []

    async def translate(self, text, src, tgt, context=()):
        self.calls.append((text, src, tgt, list(context)))
        if self.fail:
            return None
        return self.table.get((src, tgt, text))  # unknown text -> failure (None)


class FakeLLM:
    def __init__(self):
        self.seen = None

    def generate(self, messages):
        self.seen = messages
        return "Certainly, sir. How may I help?"


@pytest.fixture
def db(monkeypatch):
    rows = []

    async def add(conv_id, role, content, content_zh=None, source_lang=None):
        rows.append(dict(role=role, content=content, content_zh=content_zh, source_lang=source_lang))
        return f"id{len(rows)}"

    async def create(user_id):
        return "conv-1"

    monkeypatch.setattr(cm, "db_add_message", add)
    monkeypatch.setattr(cm, "db_create_conversation", create)
    return rows


def run(coro):
    return asyncio.run(coro)


def test_zh_mode_stores_english_for_model_and_chinese_for_display(db):
    tr = FakeTranslator({
        ("zh-TW", "en", "請幫我轉帳"): "Please help me transfer money",
        ("en", "zh-TW", "Certainly, sir. How may I help?"): "好的，先生。請問有什麼可以幫您？",
    })
    llm = FakeLLM()
    out = run(cm.handle_chat_message("u", "請幫我轉帳", llm, asyncio.Lock(), None, language_mode="zh-TW", translator=tr))

    assert out["response"] == "好的，先生。請問有什麼可以幫您？"
    assert out["response_en"] == "Certainly, sir. How may I help?"
    assert out["response_is_translated"] is True
    # The LLM only ever sees English user text.
    assert llm.seen[-1] == {"role": "user", "content": "Please help me transfer money"}
    # DB: content = English (model side), content_zh = Chinese, source_lang recorded.
    assert db[0] == dict(role="user", content="Please help me transfer money", content_zh="請幫我轉帳", source_lang="zh-TW")
    assert db[1]["content"] == "Certainly, sir. How may I help?"
    assert db[1]["content_zh"] == "好的，先生。請問有什麼可以幫您？"


def test_en_mode_does_not_translate_or_write_zh(db):
    tr = FakeTranslator({}, fail=True)
    llm = FakeLLM()
    out = run(cm.handle_chat_message("u", "hello", llm, asyncio.Lock(), None, language_mode="en", translator=tr))
    assert tr.calls == []
    assert out["response"] == out["response_en"] == "Certainly, sir. How may I help?"
    assert all(r["content_zh"] is None and r["source_lang"] is None for r in db)


def test_reply_translation_failure_falls_back_to_english(db):
    tr = FakeTranslator({("zh-TW", "en", "請幫我轉帳"): "Please help me transfer money"})
    out = run(cm.handle_chat_message("u", "請幫我轉帳", FakeLLM(), asyncio.Lock(), None, language_mode="zh-TW", translator=tr))
    assert out["response"] == "Certainly, sir. How may I help?"
    assert out["response_is_translated"] is False
    assert db[1]["content_zh"] is None


def test_prompt_translation_failure_still_answers(db):
    tr = FakeTranslator({}, fail=True)
    llm = FakeLLM()
    out = run(cm.handle_chat_message("u", "請幫我轉帳", llm, asyncio.Lock(), None, language_mode="zh-TW", translator=tr))
    assert out["response_en"] == "Certainly, sir. How may I help?"
    assert llm.seen[-1]["content"] == "請幫我轉帳"  # last-resort Chinese prompt


def test_translation_context_is_english_history(db):
    tr = FakeTranslator({("zh-TW", "en", "那它呢？"): "What about that?", ("en", "zh-TW", "Certainly, sir. How may I help?"): "好的"})
    conv = {"conversation_id": "c", "messages": [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "Tell me about my bill"},
        {"role": "assistant", "content": "Your bill is due Friday."},
    ]}
    run(cm.handle_chat_message("u", "那它呢？", FakeLLM(), asyncio.Lock(), conv, language_mode="zh-TW", translator=tr))
    assert tr.calls[0][3] == ["Tell me about my bill", "Your bill is due Friday."]
