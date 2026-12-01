# 中文模式（zh-TW language mode）

使用者可以在設定頁切換 **English** 與 **繁體中文**。切換後，語音辨識、TTS、聊天與通話紀錄、以及 LINE 詐騙警示都會跟著切換。

## 資料流

詐騙判斷模型與管家 LLM 都是英文模型，所以系統內部一律以英文處理，中文只用於顯示與語音。

```
zh-TW 使用者說話
  → Whisper（language=zh，繁體提示） → 繁體中文 content_zh
  → 翻譯 zh→en → content（英文，給 LLM 與詐騙判斷模型）
LLM 回覆（英文）→ content
  → 翻譯 en→zh → content_zh → 中文 TTS → 播放 / 中文介面
```

- `messages.content` 永遠是英文（模型讀的內容）。
- `messages.content_zh` 是繁體中文版本（英文模式為 NULL）。
- `messages.source_lang` 記錄原文語言（`zh-TW` 或 `en`）。
- API 回傳的 `content` 依使用者模式顯示；`content_en` 一律附英文原文。
- 詐騙關鍵字比對（機器人反應）以 `content_en` 為準。

## 資料庫

遷移檔：`backend/db/05-language-mode.sql`（既有資料庫需手動執行，init 腳本只在新 volume 時跑）。

- `users.language_mode`：`en`（預設）或 `zh-TW`
- `messages.content_zh`、`messages.source_lang`

## 翻譯服務

由 `TRANSLATOR_PROVIDER` 決定用哪個模型翻譯（預設 `translategemma`）：

| 值 | 說明 | 需要的設定 |
|---|---|---|
| `translategemma` | 自架 TranslateGemma（LLM host） | `TRANSLATEGEMMA_URL`、`TRANSLATEGEMMA_API_KEY`、`TRANSLATEGEMMA_MODEL` |
| `openai` | OpenAI 模型 | `OPENAI_API_KEY`、`TRANSLATION_MODEL` |

`TRANSLATOR_FALLBACK=openai` 只在 `translategemma` 失敗時退回 OpenAI（會把通話內容送到 OpenAI，預設關閉）。

翻譯失敗時保留原文，通話不中斷。

## LLM host 設定（TranslateGemma）

翻譯模型跑在 rogcf（Ubuntu，RTX 5090 Laptop 24 GB），以 Docker 部署，架構和 aupcf 的 LLM host 相同：

- **Ollama**（GPU）：`~/Projects/llm-host/docker-compose.yml`，綁在 `127.0.0.1:11434`，模型 `translategemma:4b`（`docker exec llm-host-ollama-1 ollama pull translategemma:4b`）。
- **LiteLLM proxy**：`~/Projects/llm-host/litellm-config.yaml`，綁在 `127.0.0.1:4000`，對外是 OpenAI 相容 API。
- **對外網址**：`https://llm-rog.dddanielliu.com/v1/*`（Cloudflare tunnel → `http://localhost:4000`，需要 Bearer key）。
- **key**：LiteLLM 的 master key，只放在各服務的 `.env` 的 `TRANSLATEGEMMA_API_KEY`，不要 commit。

`litellm-config.yaml` 的 model 設定：

```yaml
general_settings:
  master_key: "<不要 commit>"
model_list:
  - model_name: translategemma:4b
    litellm_params:
      model: translategemma:4b
      custom_llm_provider: openai
      api_base: http://ollama:11434/v1
      api_key: "not-needed"
```

修改後重啟 litellm：`docker compose restart litellm`。

注意：模型載入後 GPU 約剩 2.7 GB，rogcf 上還有 vLLM（scam-call-llm）和其他服務共用同一張 GPU。OLLAMA 設 `OLLAMA_MAX_LOADED_MODELS=1` 與 `OLLAMA_CONTEXT_LENGTH=4096` 來控制占用。

## 相關 API

- `GET /api/auth/language` → `{"language_mode": "en" | "zh-TW"}`
- `PUT /api/auth/language`，body `{"language_mode": "en" | "zh-TW"}`
- 聊天：`POST /api/chat/` 在 zh-TW 模式回傳中文 `message`，另附 `message_en`；音訊回應的 `X-Response-Text` 為中文，`X-Response-Text-En` 為英文。
- 通話紀錄：`GET /api/fraud/conversations/{id}/messages` 的 `content` 依模式顯示，`content_en` 為英文。
- 推播：`call_new_message` / `call_update_message` 的 `message` 含 `content`（顯示語言）與 `content_en`。

## 語音

- 中文 STT：Whisper `language=zh`，固定繁體提示（`WHISPER_ZH_PROMPT`，寫在 `fraud/src/voice_session.py`），即時辨識模型 `REALTIME_WHISPER_MODEL_ZH`（預設 `base`）。
- 中文 TTS 一律走 OpenAI TTS（Supertonic 目前只支援英文）。
- 網頁語音：`zh_TW`；Android Vosk：`vosk-model-small-cn-0.22`（簡體，後端會轉繁體）。
- Kebbi 機器人 STT 語言跟隨機器系統設定，目前無法從 app 切換。

## 測試

- `backend/chat`：`pytest tests`（翻譯、中文對話流程）。`TRANSLATEGEMMA_API_KEY` 設定後會跑 live endpoint 測試。
- `backend/fraud`：`pytest tests`（需先產生 gRPC stubs，見測試檔說明）。
- `backend/auth`：`pytest tests`（語言設定 API）。
- `backend/notify`：渲染檢查（見 PR 說明）。
- `frontend`：`flutter test`（在 vision 的 `flutter` 容器內執行）。
