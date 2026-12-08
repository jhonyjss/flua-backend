"""The Transcrição de conferência of a Gemini guided-lesson turn (flueai-app ADR 0003).

Gemini Live's own transcription pulls the learner's words toward the phrase the lesson expects, so the app
checks the repetition against this one: the same model and prompt as the OpenAI session's transcription,
which never name the phrase. Neither the audio nor the text is kept, and the log never carries the text."""
import logging
import time

import httpx
from fastapi import HTTPException

from app.core.auth import AuthUser
from app.core.config import get_settings
from app.core.http import http_client
from app.schemas.realtime import RealtimeSessionRequest
from app.services.openai_client import pcm_to_wav
from app.services.realtime import (
    _PROMPT_CAPABLE_TRANSCRIBE,
    UNAVAILABLE,
    UPSTREAM_ERROR,
    _transcription_prompt,
)

logger = logging.getLogger(__name__)

TRANSCRIPTIONS_URL = "https://api.openai.com/v1/audio/transcriptions"
SAMPLE_RATE = 16000
MAX_PCM_BYTES = 15 * SAMPLE_RATE * 2  # 15 s of 16 kHz, 16-bit mono
TIMEOUT_S = 10.0


async def transcribe(pcm: bytes | bytearray, user: AuthUser) -> str:
    settings = get_settings()
    model = settings.openai_realtime_transcribe_model
    data = {"model": model, "response_format": "json"}
    if model in _PROMPT_CAPABLE_TRANSCRIBE:
        # Like the session: no `language` (the learner mixes Portuguese and English). The name comes from the
        # account (the JWT), never from the URL, which the access log keeps.
        data["prompt"] = _transcription_prompt(RealtimeSessionRequest(), user)
    files = {"file": ("turn.wav", pcm_to_wav(pcm, SAMPLE_RATE), "audio/wav")}
    started = time.monotonic()
    try:
        async with http_client(timeout=TIMEOUT_S) as client:
            res = await client.post(
                TRANSCRIPTIONS_URL,
                data=data,
                files=files,
                headers={"Authorization": f"Bearer {settings.openai_api_key}"},
            )
    except httpx.TimeoutException as err:
        logger.warning("[Realtime] learner transcript timeout: %s", type(err).__name__)
        raise HTTPException(504, UNAVAILABLE) from err
    except httpx.HTTPError as err:
        logger.warning("[Realtime] learner transcript network error: %s", type(err).__name__)
        raise HTTPException(502, UPSTREAM_ERROR) from err
    ms = round((time.monotonic() - started) * 1000)
    if res.status_code != 200:
        logger.warning("[Realtime] learner transcript upstream error %s ms=%d", res.status_code, ms)
        raise HTTPException(502, UPSTREAM_ERROR)
    try:
        text = res.json().get("text")
    except ValueError:
        text = None
    if not isinstance(text, str):
        logger.warning("[Realtime] learner transcript response without text ms=%d", ms)
        raise HTTPException(502, UPSTREAM_ERROR)
    # Size and time only: never the text.
    logger.info("[Realtime] learner transcript bytes=%d ms=%d model=%s", len(pcm), ms, model)
    return text.strip()
