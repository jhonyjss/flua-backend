"""Gemini Live — ephemeral auth token for the app's guided lesson and Plantão (flueai-app ADRs 0002 and 0004).

The app opens the Live WebSocket straight to Google with a one-use token minted here; the API key never
leaves the backend. The token locks Flua's setup (model, audio, voice, instructions, tools, turn-taking), so
that a tampered app cannot change those. The setup fields outside LOCKED_SETUP_FIELDS stay open to the client:
sessionResumption (on purpose, for the app's resumption handle), proactivity, historyConfig and labels."""
import asyncio
import logging
from datetime import UTC, datetime, timedelta

import httpx
from fastapi import HTTPException

from app.core import clock
from app.core.auth import AuthUser
from app.core.config import get_settings
from app.core.http import http_client
from app.schemas.realtime import RealtimeSessionRequest
from app.services import plantao, plantao_wallet
from app.services.realtime import (
    GUIDED_LESSON_TOOL,
    UNAVAILABLE,
    UPSTREAM_ERROR,
    build_tutor_instructions_from_request,
    prompt_version,
)

logger = logging.getLogger(__name__)

TOKEN_URL = "https://generativelanguage.googleapis.com/v1beta/auth_tokens"
TOKEN_TIMEOUT_S = 18.0
# The Plantão has OpenAI in reserve and the app gives up on the request after 15 s: a silent or slow Google must
# leave the reserve time to answer. This one bounds the whole call (httpx alone counts it per phase).
PLANTAO_TOKEN_TIMEOUT_S = 5.0

# The Plantão's voice, as a part of its own after the prompt (the OpenAI prompt and its eval stay as they are).
# Gemini's native-audio models pick the language themselves and take no language code; what steers them is the
# instruction. The prompt is mostly Portuguese, which pulled an accent into Flua's English.
# By the language being learned, then by the one guiding: English with Portuguese explanations, or Portuguese with
# English phrases. A language with no note of its own is an error, never English.
_PORTUGUESE_NOTE = (
    "Teach Brazilian Portuguese. Speak it naturally with a native Brazilian accent. "
    "Use English only for guidance as specified in the conversation rules."
)
_SPANISH_ACCENT = (
    "a neutral Latin American accent, like a native speaker: never let Portuguese vowels, nasal sounds or rhythm "
    "into your Spanish"
)
PLANTAO_VOICE_NOTES = {"en": {
    "en": (
        "Voice: speak English like a native speaker from the United States, with an American accent. "
        "When you explain in Portuguese, speak natural Brazilian Portuguese. The learner's language choice "
        "follows the Troca de idioma section: ask before you switch. Use the American accent whenever you speak "
        "English."
    ),
    "pt": (
        "Voice: speak natural Brazilian Portuguese. When you say English words or phrases, "
        "pronounce them with an American accent."
    ),
}, "es": {
    "es": (
        f"Voice: speak Spanish with {_SPANISH_ACCENT}. When you explain in Portuguese, speak natural Brazilian "
        "Portuguese. The learner's language choice follows the Troca de idioma section."
    ),
    "pt": f"Voice: speak natural Brazilian Portuguese. When you say Spanish words or phrases, use {_SPANISH_ACCENT}.",
}, "pt": {"en": _PORTUGUESE_NOTE, "pt": _PORTUGUESE_NOTE}}
# Legacy sessions have a fixed setup margin. Relay credentials use only the bounded opening window.
# Google's CreateAuthTokenConfig rejects further messages at expiry. Immediate socket closure is optional.
TOKEN_LIFETIME = timedelta(minutes=30)
TOKEN_MARGIN = timedelta(seconds=30)
# The app must open its session this soon after the mint, and never after the token ends.
NEW_SESSION_WINDOW = timedelta(minutes=1)

# The setup fields the token locks, as fieldMask paths. UNVERIFIED: Google's docs do not show the path format
# (relative to bidiGenerateContentSetup, as here, or prefixed with it). For the Plantão, ticket 05 of flueai-app
# docs/specs/2026-12-11-gemini-no-plantao checks it against the real API: from the client, send `tools` and a
# different instruction, and Google must refuse or ignore both. The Plantão's setup has no `tools` field, so
# only this mask keeps a client from adding one. sessionResumption is deliberately left out.
LOCKED_SETUP_FIELDS = (
    "model,generationConfig,systemInstruction,tools,realtimeInputConfig,"
    "inputAudioTranscription,outputAudioTranscription,contextWindowCompression"
)


class TokenFailed(HTTPException):
    """Google gave no token. The same HTTP error the route always answered, plus why (ADR 0005), for the Plantão's
    reserve: "quota" (429 or RESOURCE_EXHAUSTED: credit or quota over), "denied" (401/403: key suspended, billing
    off), "timeout" (no answer in time, or the network failed) or "upstream" (anything else from Google).
    `google_status`: the status Google answered, for the log; None when it did not answer."""

    def __init__(self, status_code: int, detail: str, reason: str, google_status: int | None = None) -> None:
        super().__init__(status_code, detail)
        self.reason = reason
        self.google_status = google_status


# google.rpc.ErrorInfo reasons of a key Google will not take: it answers them as 400 INVALID_ARGUMENT.
KEY_REFUSED = ("API_KEY_INVALID", "API_KEY_EXPIRED")


def _google_error(res: httpx.Response) -> tuple[str, list[str]]:
    """Google's error status (google.rpc.Code name) and its ErrorInfo reasons, when the body is Google's JSON."""
    try:
        error = res.json().get("error")
    except (ValueError, AttributeError):
        return "", []
    if not isinstance(error, dict):
        return "", []
    details = error.get("details") if isinstance(error.get("details"), list) else []
    reasons = [str(d.get("reason", "")) for d in details if isinstance(d, dict)]
    return str(error.get("status", "")), reasons


def _refusal_reason(res: httpx.Response) -> str:
    """Why Google refused the token, from its HTTP status and its error's status and reasons."""
    status, reasons = _google_error(res)
    if res.status_code == 429 or status == "RESOURCE_EXHAUSTED" or "RESOURCE_EXHAUSTED" in res.text:
        return "quota"
    if (
        res.status_code in (401, 403)
        or status in ("UNAUTHENTICATED", "PERMISSION_DENIED")
        or any(reason in KEY_REFUSED for reason in reasons)
        or any(reason in res.text for reason in KEY_REFUSED)
    ):
        return "denied"
    return "upstream"


def _rfc3339(moment: datetime, *, precise: bool = False) -> str:
    return moment.astimezone(UTC).isoformat(timespec="auto" if precise else "seconds").replace("+00:00", "Z")


def _guided_tool() -> dict:
    """registrar_resultado as a Gemini function declaration. BLOCKING: Flua waits for the app's answer (the
    next step) before she goes on, so she never praises a repetition the app then rejects. BLOCKING is valid
    on gemini-4-live only in the default or MINIMAL thinking mode: setup_config sets no thinkingConfig."""
    return {
        "name": GUIDED_LESSON_TOOL["name"],
        "description": GUIDED_LESSON_TOOL["description"],
        "behavior": "BLOCKING",
        "parameters": GUIDED_LESSON_TOOL["parameters"],
    }


def setup_config(instructions: str, req: RealtimeSessionRequest) -> dict:
    """The session's locked setup. Only the guided lesson has a tool: the Plantão's mask still names `tools`
    with none here, so a tampered app cannot add one. The Plantão also sets no language code (the guided lesson
    keeps GEMINI_LIVE_LANGUAGE_CODE): its conversation is English with Portuguese explanations, and the model
    follows the voice note of its language instead."""
    settings = get_settings()
    mode = req.mode
    speech: dict = {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": settings.gemini_live_voice}}}
    if settings.gemini_live_language_code and mode != "plantao":
        speech["languageCode"] = settings.gemini_live_language_code
    config = {
        "model": f"models/{settings.gemini_live_model}",
        "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": speech},
        "systemInstruction": {"parts": [{"text": instructions}]},
        # The app sends activityStart/activityEnd: the turns stay client-driven.
        "realtimeInputConfig": {"automaticActivityDetection": {"disabled": True}},
        "inputAudioTranscription": {},
        "outputAudioTranscription": {},
        "contextWindowCompression": {"slidingWindow": {}},
    }
    if mode == "guided_lesson":
        config["tools"] = [{"functionDeclarations": [_guided_tool()]}]
    elif mode == "plantao":
        note = PLANTAO_VOICE_NOTES[req.plantao.targetLanguage][req.plantao.language]
        config["systemInstruction"]["parts"].append({"text": note})
    return config


def token_lifetime(balance_seconds: int | None) -> timedelta:
    """The token's life for a session with `balance_seconds` left (None: no balance ends it)."""
    if balance_seconds is None:
        return TOKEN_LIFETIME
    return timedelta(seconds=max(0, balance_seconds)) + TOKEN_MARGIN


def relay_lifetime(balance_seconds: int, opening_seconds: int) -> timedelta:
    # Only the server sees this one-use credential. Its clock starts at mint, whereas the
    # wallet starts at setupComplete. The relay still stops on the database deadline.
    return timedelta(seconds=balance_seconds + opening_seconds)


async def create_session(
    req: RealtimeSessionRequest, user: AuthUser, balance_seconds: int | None = None, *, relay: bool = False,
) -> dict:
    """Mint the one-use token; returns the same fields as the OpenAI session, with provider "gemini".
    `balance_seconds`: what the session may still last (token_lifetime)."""
    # As on OpenAI: neither mode reads Flua's memory of mistakes, and the Plantão reads its own summaries.
    summaries = await plantao.memory(user.id, req.plantao.targetLanguage) if req.mode == "plantao" else []
    instructions = build_tutor_instructions_from_request(req, user, plantao_summaries=summaries)
    return await _mint(req, instructions, balance_seconds, relay)


async def first_conversation(req: RealtimeSessionRequest, instructions: str, seconds: int) -> dict:
    """An isolated, fixed Plantão with no account, history or provider credential on the device."""
    return await _mint(req, instructions, seconds, True)


async def _mint(req: RealtimeSessionRequest, instructions: str, balance_seconds: int | None, relay: bool) -> dict:
    settings = get_settings()
    now = clock.now()
    window = plantao_wallet.connection_window(req, balance_seconds)
    if window is not None and balance_seconds is not None:
        # Preserve sub-second precision for the final second of a hold.
        lifetime = relay_lifetime(balance_seconds, window) if relay else timedelta(seconds=balance_seconds)
        expires = _rfc3339(now + lifetime, precise=True)
        connect_by = _rfc3339(now + timedelta(seconds=window), precise=True)
    else:
        expire = now + token_lifetime(balance_seconds)
        expires = _rfc3339(expire)
        connect_by = _rfc3339(min(now + NEW_SESSION_WINDOW, expire))
    body = {
        "uses": 1,
        "expireTime": expires,
        "newSessionExpireTime": connect_by,
        "bidiGenerateContentSetup": setup_config(instructions, req),
        "fieldMask": LOCKED_SETUP_FIELDS,
    }
    model = settings.gemini_live_model
    # No retry: a failed mint costs nothing. A failure raises; the route answers the Plantão with OpenAI instead
    # (ADR 0004) and passes it on for the guided lesson, whose provider never changes (ADR 0002).
    # httpx's timeout counts per phase (connect, write, read, pool). The Plantão also bounds the whole call.
    total = PLANTAO_TOKEN_TIMEOUT_S if req.mode == "plantao" else None
    try:
        async with http_client(timeout=total or TOKEN_TIMEOUT_S) as client:
            call = client.post(TOKEN_URL, json=body, headers={"x-goog-api-key": settings.gemini_api_key})
            res = await asyncio.wait_for(call, total)
    except (httpx.HTTPError, TimeoutError) as err:  # timeout / network, as on OpenAI
        logger.warning("gemini token timeout or network error: %s", type(err).__name__)
        raise TokenFailed(504, UNAVAILABLE, "timeout") from err
    if res.status_code != 200:
        logger.warning("gemini token upstream error %s", res.status_code)
        raise TokenFailed(502, UPSTREAM_ERROR, _refusal_reason(res), res.status_code)
    try:
        data = res.json()
    except ValueError:
        data = None
    token = data.get("name") if isinstance(data, dict) else None
    if not isinstance(token, str) or not token:
        logger.warning("gemini token response without a token name")
        raise TokenFailed(502, UPSTREAM_ERROR, "upstream", res.status_code)
    # Provider and model only: never the key, the token, the instructions or Google's error body.
    logger.info("[Realtime] session provider=gemini model=%s language=%s mode=%s", model, req.language, req.mode)
    return {
        "provider": "gemini",
        "clientSecret": token,
        "model": model,
        "instructions": instructions,
        "goalTool": False,
        "promptVersion": prompt_version(),
    }
