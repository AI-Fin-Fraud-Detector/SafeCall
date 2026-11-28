"""zh-TW language mode in the phone pipeline.

Needs the generated gRPC stubs (src/protos/voice_pb2*.py). The Docker build creates them;
locally run `python -m grpc_tools.protoc -I src/protos --python_out=src/protos --grpc_python_out=src/protos src/protos/voice.proto`
in a scratch copy, or skip this module.
"""

import asyncio
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("OPENAI_API_KEY", "test")
voice_session = pytest.importorskip("src.voice_session")
from src.translation import Translator, TranslatorConfig  # noqa: E402


class FakeTranslator(Translator):
    def __init__(self, table):
        super().__init__(TranslatorConfig(
            provider="openai", model="m", translategemma_url=None, translategemma_model="m",
            fallback=None, translategemma_api_key="x", translategemma_timeout=5,
        ), client=SimpleNamespace())
        self.table = table
        self.calls = []

    async def translate(self, text, src, tgt, context=()):
        self.calls.append((text, src, tgt, list(context)))
        return self.table.get((src, tgt, text))


class FakeChat:
    def __init__(self, reply):
        self.reply = reply
        self.kwargs = None

        async def create(**kwargs):
            self.kwargs = kwargs
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=self.reply))])

        self.completions = SimpleNamespace(create=create)


class FakeSpeech:
    def __init__(self, pcm_bytes):
        self.calls = []

        async def create(**kwargs):
            self.calls.append(kwargs)
            return SimpleNamespace(content=pcm_bytes)

        self.speech = SimpleNamespace(create=create)


def make_client(reply=None, pcm=b""):
    chat = FakeChat(reply)
    speech = FakeSpeech(pcm)
    return SimpleNamespace(chat=chat, audio=SimpleNamespace(speech=speech.speech)), chat, speech


def make_session(mode, tr):
    s = voice_session._Session("00000000-0000-0000-0000-000000000001", db_pool=None, redis_client=None)
    s.language_mode = mode
    s.translator = tr
    s.conversation_id = "00000000-0000-0000-0000-000000000002"
    s.messages = [{"id": None, "role": "system", "content": "SYS"}]
    saved = []

    async def save(role, content, metadata=None, content_zh=None, source_lang=None):
        saved.append(dict(role=role, content=content, content_zh=content_zh, source_lang=source_lang))
        return f"msg{len(saved)}"

    s._save_message = save
    s._saved = saved
    return s


def run(coro):
    return asyncio.run(coro)


def test_translate_user_text_uses_english_history_as_context():
    tr = FakeTranslator({("zh-TW", "en", "那它呢？"): "What about that?"})
    s = make_session("zh-TW", tr)
    s.messages += [
        {"id": None, "role": "user", "content": "Tell me about my bill"},
        {"id": None, "role": "assistant", "content": "Your bill is due Friday."},
    ]
    assert run(s._translate_user_text("那它呢？")) == "What about that?"
    assert tr.calls[0][3] == ["Tell me about my bill", "Your bill is due Friday."]


def test_translate_user_text_falls_back_to_chinese_on_failure():
    s = make_session("zh-TW", FakeTranslator({}))
    assert run(s._translate_user_text("請轉帳")) == "請轉帳"


def test_prepare_user_message_stores_english_and_chinese_twin():
    s = make_session("zh-TW", FakeTranslator({}))
    s.user_uuid = None  # skip pushes
    run(s._prepare_user_message("Please transfer money", False, content_zh="請轉帳"))
    assert s._saved == [dict(role="user", content="Please transfer money", content_zh="請轉帳", source_lang="zh-TW")]
    assert s.messages[-1]["content"] == "Please transfer money"


def test_call_llm_zh_mode_translates_reply_and_stores_both():
    tr = FakeTranslator({("en", "zh-TW", "Certainly, sir."): "好的，先生。"})
    s = make_session("zh-TW", tr)
    client, chat, _ = make_client(reply="Certainly, sir.")
    out = run(s._call_llm(client))
    assert out["content"] == "Certainly, sir."
    assert out["content_display"] == "好的，先生。"
    assert s._saved[-1] == dict(role="assistant", content="Certainly, sir.", content_zh="好的，先生。", source_lang="en")
    # The model itself sees only English history.
    assert all(m["role"] in ("system", "user", "assistant") for m in chat.kwargs["messages"])


def test_call_llm_en_mode_never_translates():
    tr = FakeTranslator({})
    s = make_session("en", tr)
    client, _, _ = make_client(reply="Certainly, sir.")
    out = run(s._call_llm(client))
    assert tr.calls == []
    assert out["content_display"] == "Certainly, sir."
    assert s._saved[-1] == dict(role="assistant", content="Certainly, sir.", content_zh=None, source_lang=None)


def test_tts_zh_uses_openai_even_when_supertonic_enabled(monkeypatch):
    monkeypatch.setattr(voice_session, "USE_SUPERTONIC_TTS", True)
    s = make_session("zh-TW", FakeTranslator({}))
    s.interrupt_event = asyncio.Event()
    s.response_queue = asyncio.Queue()
    s.audio_sent = False
    client, _, speech = make_client(pcm=b"\x00\x01" * 2400)
    run(s._stream_tts(client, "好的，先生。", zh=True))
    assert speech.calls and speech.calls[0]["input"] == "好的，先生。"


@pytest.mark.parametrize("mode,lang,realtime,prompt", [
    ("en", "en", "tiny", None),
    ("zh-TW", "zh", voice_session.REALTIME_WHISPER_MODEL_ZH, voice_session.WHISPER_ZH_PROMPT),
])
def test_stt_language_follows_mode(monkeypatch, mode, lang, realtime, prompt):
    import sys
    import types

    captured = {}

    class FakeRecorder:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def feed_audio(self, _):
            pass

    fake = types.ModuleType("RealtimeSTT")
    fake.AudioToTextRecorder = FakeRecorder
    monkeypatch.setitem(sys.modules, "RealtimeSTT", fake)

    s = make_session(mode, FakeTranslator({}))
    s._on_realtime_update = lambda text: None
    s._initialize_stt()
    assert captured["language"] == lang
    assert captured["realtime_model_type"] == realtime
    if prompt is None:
        assert "initial_prompt" not in captured
    else:
        assert captured["initial_prompt"] == prompt
        assert captured["initial_prompt_realtime"] == prompt
