import asyncio
import json
import urllib.parse
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, File, Header, HTTPException, Query, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

# Import the database module itself to access its global variables correctly.
from .db_manager import database, get_user_latest_conversation
from .db_manager.database import get_user_language_mode

# Import specific functions needed.
from .dialogue.conversation_manager import handle_chat_message  # New import
from .translation import Translator
from .llm_pipeline import LLMPipeline  # SYSTEM_PROMPT no longer directly imported here
from .sentiment import classify_sentiment
from .tts_service import TTSService


class UserMessage(BaseModel):
    prompt: str
    initiate_conversation: Optional[bool] = False


llm: LLMPipeline | None = None
tts_service: TTSService | None = None
generate_lock = asyncio.Lock()
# Translator reads TRANSLATOR_PROVIDER / TRANSLATION_MODEL / TRANSLATEGEMMA_* from the environment.
translator = Translator()


@asynccontextmanager
async def lifespan(app: FastAPI):
    global llm, tts_service
    await database.connect_to_db()
    # Check if the redis_client was successfully initialized before using it.
    if database.redis_client:
        await database.redis_client.ping()  # Establishes connection and checks health
    else:
        raise RuntimeError(
            "Redis client could not be initialized. Application cannot start."
        )
    llm = LLMPipeline()
    tts_service = TTSService()
    llm.warmup()
    yield
    await database.close_db_connection()
    await database.close_redis_connection()


# async def publish_events(
#     user_id: str, installation_id: str, text: str, message_id: str, conversation_id: str
# ):
#     """Publishes events to Redis for other services to consume."""
#     # Event for the socket gateway to broadcast the text message
#     gateway_event = {
#         "type": "text_broadcast",
#         "user_id": user_id,
#         "conversation_id": conversation_id,
#         "message_id": message_id,
#         "text": text,
#     }
#     # Event for the TTS service to generate audio for the specific device
#     tts_event = {
#         "type": "tts_generation_request",
#         "user_id": user_id,
#         "installation_id": installation_id,
#         "conversation_id": conversation_id,
#         "message_id": message_id,
#         "text": text,
#     }
#     # Ensure the client is available before publishing
#     if database.redis_client:
#         # XADD adds events to a stream. The '*' generates a unique ID.
#         await database.redis_client.xadd("app_stream", gateway_event)
#         await database.redis_client.xadd("app_stream", tts_event)
#         print(
#             f"[Chat Service] Added text_broadcast and tts_generation_request to stream for user {user_id}"
#         )
#     else:
#         print(
#             "[Chat Service] ERROR: Redis client not available. Cannot publish events."
#         )


app = FastAPI(lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health_check():
    return {"status": "healthy"}


async def _classify_and_log_sentiment(text: str, message_id: str) -> dict | None:
    sentiment = await classify_sentiment(text)
    if sentiment:
        print(
            f"[INFO] Sentiment for message {message_id}: "
            f"label={sentiment['label']} scores={json.dumps(sentiment['scores'])}"
        )
    return sentiment


@app.post("/api/chat/")
async def chat_message(
    message: UserMessage,
    x_user_id: str | None = Header(None, alias="X-User-Id"),
    x_email: str | None = Header(None, alias="X-Email"),
    x_installation_id: str | None = Header("", alias="X-Installation-Id"),
    text_only: str = Query(None),
):
    """Generate and persist a chat reply, returning JSON or MP3 audio.

    Reuse the user's latest chat conversation unless
    ``message.initiate_conversation`` is true; create one if none is selected.
    Only ``text_only="true"`` selects JSON, which includes the reply, message
    and conversation IDs, user and installation IDs, and ``sentiment``
    (None when classification is disabled or fails).

    Audio responses carry URL-encoded text and IDs in headers, plus
    ``X-Sentiment-Label`` and JSON-encoded ``X-Sentiment-Scores`` for truthy
    sentiment results. Speech generation or audio response construction errors
    return JSON with the same fields and ``error="TTS generation failed"``.
    Conversation lookup, persistence, and reply generation errors propagate.

    Raises:
        HTTPException: With status 400 if ``X-User-Id`` or
            ``X-Installation-Id`` is missing or empty.
        ValueError: If the user ID cannot be parsed as a UUID during
            database access.
    """
    print(
        f"[DEBUG] Received message from {x_email} ({x_user_id}) on device {x_installation_id}: {message.prompt}"
    )

    if not x_user_id:
        raise HTTPException(
            status_code=400,
            detail="X-User-Id header is required.",
        )
    if not x_installation_id:
        raise HTTPException(
            status_code=400,
            detail="X-Installation-Id header is required.",
        )

    # NOTE: Assumes handle_chat_message is updated to return a dictionary
    # e.g., {'response': '...', 'message_id': '...'}
    conversation = (
        await get_user_latest_conversation(x_user_id)
        if not message.initiate_conversation
        else None
    )

    language_mode = await get_user_language_mode(x_user_id)

    response_data = await handle_chat_message(
        user_id=x_user_id,
        prompt=message.prompt,
        llm_pipeline=llm,
        generate_lock=generate_lock,
        conversation=conversation,
        language_mode=language_mode,
        translator=translator,
    )
    assistant_response = response_data["response"]  # user-facing (Chinese in zh-TW mode)
    assistant_response_en = response_data["response_en"]
    conversation_id = response_data["conversation_id"]
    assistant_message_id = response_data["message_id"]

    # Sentiment is computed on the English reply (the classifier is English-side).
    sentiment_task = asyncio.create_task(
        _classify_and_log_sentiment(assistant_response_en, assistant_message_id)
    )

    if text_only == "true":
        sentiment = await sentiment_task
        return {
            "message": assistant_response,
            "message_en": assistant_response_en,
            "language_mode": response_data["language_mode"],
            "message_id": assistant_message_id,
            "conversation_id": conversation_id,
            "recipient_user_id": x_user_id,
            "source_installation_id": x_installation_id,
            "sentiment": sentiment,
        }

    # Generate audio from text using TTS service
    try:
        audio_bytes = await tts_service.generate_speech_bytes(assistant_response)
        sentiment = await sentiment_task

        # Create response with audio file and text in headers
        headers = {
            "X-Response-Text": urllib.parse.quote(assistant_response),
            "X-Response-Text-En": urllib.parse.quote(assistant_response_en),
            "X-Language-Mode": response_data["language_mode"],
            "X-Message-Id": assistant_message_id,
            "X-Conversation-Id": conversation_id,
            "X-Recipient-User-Id": x_user_id,
            "X-Source-Installation-Id": x_installation_id,
            "Content-Disposition": "attachment; filename=response.mp3",
        }
        if sentiment:
            headers["X-Sentiment-Label"] = sentiment["label"]
            headers["X-Sentiment-Scores"] = json.dumps(sentiment["scores"])
        response = Response(
            content=audio_bytes,
            media_type="audio/mpeg",
            headers=headers,
        )

        # Asynchronously publish events to Redis (for socket gateway)
        # asyncio.create_task(
        #     publish_events(
        #         x_user_id,
        #         x_installation_id,
        #         assistant_response,
        #         assistant_message_id,
        #         conversation_id,
        #     )
        # )

        return response

    except Exception as e:
        print(f"[ERROR] TTS generation failed: {e}")
        sentiment = await sentiment_task
        # Fallback to JSON response if TTS fails
        return {
            "message": assistant_response,
            "message_en": assistant_response_en,
            "language_mode": response_data["language_mode"],
            "message_id": assistant_message_id,
            "conversation_id": conversation_id,
            "recipient_user_id": x_user_id,
            "source_installation_id": x_installation_id,
            "sentiment": sentiment,
            "error": "TTS generation failed",
        }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
