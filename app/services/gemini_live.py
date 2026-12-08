"""Gemini Live — ephemeral auth token for the app's guided lesson (flueai-app ADR 0002).

The app opens the Live WebSocket straight to Google with a one-use token minted here; the API key never
leaves the backend. The token locks Flua's setup (model, audio, voice, instructions, tool, turn-taking), so
a tampered app cannot change her; only sessionResumption stays open, for the app's resumption handle."""
import logging
from datetime import UTC, datetime, timedelta

import httpx
from fastapi import HTTPException

from app.core.auth import AuthUser
from app.core.config import get_settings
from app.core.http import http_client
from app.schemas.realtime import RealtimeSessionRequest
from app.services.realtime import (
    GUIDED_LESSON_TOOL,
    build_tutor_instructions_from_request,
    prompt_version,
)

logger = logging.getLogger(__name__)

TOKEN_URL = "https://generativelanguage.googleapis.com/v1beta/auth_tokens"
TOKEN_TIMEOUT_S = 18.0
TOKEN_LIFETIME = timedelta(minutes=30)
# The app must open its session this soon after the mint; resumptions within TOKEN_LIFETIME reuse it.
NEW_SESSION_WINDOW = timedelta(minutes=1)

# The setup fields the token locks, as fieldMask paths. UNVERIFIED: Google's docs do not show the path format
# (relative to bidiGenerateContentSetup, as here, or prefixed with it). Ticket 06 checks it against the real
# API with the key (rollout step 2) before any paid session. sessionResumption is deliberately left out.
LOCKED_SETUP_FIELDS = (
    "model,generationConfig,systemInstruction,tools,realtimeInputConfig,"
    "inputAudioTranscription,outputAudioTranscription,contextWindowCompression"
)

UNAVAILABLE = "O serviço de voz está temporariamente indisponível. Tente novamente."
UPSTREAM_ERROR = "O serviço de voz retornou um erro. Tente novamente em instantes."


def _rfc3339(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _guided_tool() -> dict:
    """registrar_resultado as a Gemini function declaration. NON_BLOCKING: Flua keeps talking while the app
    answers it, so the app (not the tool call) decides when the lesson advances."""
    return {
        "name": GUIDED_LESSON_TOOL["name"],
        "description": GUIDED_LESSON_TOOL["description"],
        "behavior": "NON_BLOCKING",
        "parameters": GUIDED_LESSON_TOOL["parameters"],
    }


def setup_config(instructions: str) -> dict:
    settings = get_settings()
    speech: dict = {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": settings.gemini_live_voice}}}
    if settings.gemini_live_language_code:
        speech["languageCode"] = settings.gemini_live_language_code
    return {
        "model": f"models/{settings.gemini_live_model}",
        "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": speech},
        "systemInstruction": {"parts": [{"text": instructions}]},
        "tools": [{"functionDeclarations": [_guided_tool()]}],
        # The app sends activityStart/activityEnd: the guided lesson's turns stay client-driven.
        "realtimeInputConfig": {"automaticActivityDetection": {"disabled": True}},
        "inputAudioTranscription": {},
        "outputAudioTranscription": {},
        "contextWindowCompression": {"slidingWindow": {}},
    }


async def create_session(req: RealtimeSessionRequest, user: AuthUser) -> dict:
    """Mint the one-use token; returns the same fields as the OpenAI session, with provider "gemini"."""
    settings = get_settings()
    # The guided lesson follows the app's script and skips Flua's memory of mistakes, as on OpenAI.
    instructions = build_tutor_instructions_from_request(req, user)
    now = datetime.now(UTC)
    body = {
        "uses": 1,
        "expireTime": _rfc3339(now + TOKEN_LIFETIME),
        "newSessionExpireTime": _rfc3339(now + NEW_SESSION_WINDOW),
        "bidiGenerateContentSetup": setup_config(instructions),
        "fieldMask": LOCKED_SETUP_FIELDS,
    }
    model = settings.gemini_live_model
    # Provider and model only: never the key, the token, the instructions or Google's error body.
    logger.info("[Realtime] session provider=gemini model=%s language=%s mode=%s", model, req.language, req.mode)
    # No fallback to OpenAI on failure: the provider chosen is the session's (ADR 0002). No retry either: a
    # failed mint costs nothing and the app's own retry asks for a new session.
    try:
        async with http_client(timeout=TOKEN_TIMEOUT_S) as client:
            res = await client.post(TOKEN_URL, json=body, headers={"x-goog-api-key": settings.gemini_api_key})
    except httpx.HTTPError as err:  # timeout / network, as on OpenAI
        logger.warning("gemini token timeout or network error: %s", type(err).__name__)
        raise HTTPException(504, UNAVAILABLE) from err
    if res.status_code != 200:
        logger.warning("gemini token upstream error %s", res.status_code)
        raise HTTPException(502, UPSTREAM_ERROR)
    try:
        token = res.json().get("name")
    except ValueError:
        token = None
    if not isinstance(token, str) or not token:
        logger.warning("gemini token response without a token name")
        raise HTTPException(502, UPSTREAM_ERROR)
    return {
        "provider": "gemini",
        "clientSecret": token,
        "model": model,
        "instructions": instructions,
        "goalTool": False,
        "promptVersion": prompt_version(),
    }
