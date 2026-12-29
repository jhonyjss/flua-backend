"""Short-lived, account-bound grants to hear a specific correction. No transcript or audio storage."""
import base64
import hashlib
import hmac
import json
import time
from uuid import UUID

from app.core.config import get_settings
from app.core.http import http_client
from app.services import supabase_admin as db

TOKEN_TTL = 30 * 60
MAX_WAV = 2_000_000


def _signature(user_id: str, prefix: str, natural: str) -> str:
    secret = get_settings().supabase_service_key
    if not secret:
        raise RuntimeError("missing server key")
    # Key separation from other application signatures. The grant itself includes no lesson text.
    key = hmac.digest(secret.encode(), b"flua/plantao/correction-audio/v1", "sha256")
    message = json.dumps([user_id, prefix, natural], separators=(",", ":")).encode()
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def issue_audio_token(user_id: str, session_id: str, natural: str) -> str:
    prefix = f"{session_id}.{int(time.time()) + TOKEN_TTL}"
    return f"{prefix}.{_signature(user_id, prefix, natural)}"


def authorized_session(user_id: str, token: str, natural: str) -> str | None:
    try:
        session, expires, signature = token.split(".")
        if not signature.isascii() or not hmac.compare_digest(
            signature, _signature(user_id, f"{session}.{expires}", natural)
        ):
            return None
        if int(expires) <= time.time():
            return None
        return str(UUID(session))
    except ValueError:
        return None


async def _kore(text: str, language: str) -> bytes:
    cfg = get_settings()
    if not cfg.gemini_api_key or not cfg.gemini_live_voice:
        raise RuntimeError("voice unavailable")
    async with http_client(timeout=18) as client:
        result = await client.post(
            "https://generativelanguage.googleapis.com/v1beta/interactions",
            headers={"x-goog-api-key": cfg.gemini_api_key},
            json={
                "model": cfg.gemini_plantao_tts_model,
                "store": False,
                "input": [{"type": "user_input", "content": [{
                    "type": "text", "text": text,
                    "annotations": [{"type": "speech_metadata", "style": f"Warm, clear, unhurried {language} tutor."}],
                }]}],
                "response_format": {"type": "audio"},
                "generation_config": {"speech_config": [{"voice": cfg.gemini_live_voice}]},
            },
        )
    result.raise_for_status()
    audio = next(
        part["data"] for step in reversed(result.json()["steps"]) if step["type"] == "model_output"
        for part in reversed(step["content"]) if part["type"] == "audio"
    )
    return base64.b64decode(audio, validate=True)


async def _marin(text: str, language: str) -> bytes:
    cfg = get_settings()
    if not cfg.openai_api_key:
        raise RuntimeError("voice unavailable")
    async with http_client(timeout=18) as client:
        result = await client.post(
            "https://api.openai.com/v1/audio/speech",
            headers={"Authorization": f"Bearer {cfg.openai_api_key}"},
            json={
                "model": "gpt-4o-mini-tts", "voice": "marin", "input": text, "response_format": "wav",
                "instructions": f"Read the phrase exactly once as a warm, clear, unhurried {language} tutor.",
            },
        )
    result.raise_for_status()
    return result.content


_SPOKEN = {"en": "American English", "es": "Latin American Spanish", "pt": "Brazilian Portuguese"}


async def render_clip(user_id: str, session_id: str, natural: str) -> str:
    # Use the provider of the last connection (including an OpenAI fallback), never a client voice ID.
    session = await db.select_one("plantao_sessions", {"user_id": user_id, "session_id": session_id})
    provider = (session or {}).get("provider")
    language = _SPOKEN[(session or {}).get("target_language", "en")]
    if provider == "gemini":
        wav = await _kore(natural, language)
    elif provider == "openai":
        wav = await _marin(natural, language)
    else:
        raise RuntimeError("no voice for this session")
    if not 44 < len(wav) <= MAX_WAV or wav[:4] != b"RIFF" or wav[8:12] != b"WAVE":
        raise ValueError("invalid clip")
    return base64.b64encode(wav).decode("ascii")
