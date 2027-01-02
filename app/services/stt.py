"""STT — Deepgram + Whisper; JSON base64 and multipart (parity with transcribe.post.ts)."""
from __future__ import annotations

import base64
import math
import os
import re

from fastapi import HTTPException

from app.core.config import get_settings
from app.core.http import http_client
from app.core.rate_limit import DAY_IS_OVER, give_back, spend
from app.schemas.ai import TranscribeJsonRequest, TranscribeResult, TranscribeWord
from app.services.openai_client import transcribe_whisper

# On every call: without it Deepgram may keep the learner's voice to train its models.
# https://developers.deepgram.com/docs/the-deepgram-model-improvement-partnership-program
NO_TRAINING = "mip_opt_out=true"

# Providers charge by the minute of audio, not by the byte: silence compresses to almost nothing.
AUDIO_SECONDS_PER_DAY = 3600
LEAST_BYTES_PER_SECOND = 150  # the most a file can hide: about 190 a second in a silent FLAC


def _hold(user_id: str, seconds: int) -> None:
    if not spend(f"audio:{user_id}", seconds, AUDIO_SECONDS_PER_DAY):
        raise HTTPException(429, DAY_IS_OVER)


def _audio_type(content_type: str) -> str:
    """The type the client names, when it is a recording. Deepgram reads application/json as the address of a file to
    download, with its own far larger cap. Refusing would cut off a phone that names its file oddly."""
    kind = content_type.split(";")[0].strip().lower()
    return kind if re.fullmatch(r"(?:audio|video)/[a-z0-9.+-]+", kind) else "application/octet-stream"


async def transcribe_deepgram_pcm(
    audio: bytes,
    *,
    sample_rate: int = 16000,
    language: str = "en",
) -> TranscribeResult:
    settings = get_settings()
    if not settings.deepgram_api_key:
        raise HTTPException(500, "DEEPGRAM_API_KEY not configured")

    is_multi = language == "multi"
    dg_lang = "multi" if is_multi else (language.split("-")[0] or "en")
    params = (
        f"model=nova-2&language={dg_lang}&smart_format=true&punctuate=true"
        f"&encoding=linear16&sample_rate={sample_rate}&channels=1&{NO_TRAINING}"
    )
    if is_multi:
        params += "&detect_language=true"

    async with http_client(timeout=60.0) as client:
        res = await client.post(
            f"https://api.deepgram.com/v1/listen?{params}",
            content=audio,
            headers={
                "Authorization": f"Token {settings.deepgram_api_key}",
                "Content-Type": "application/octet-stream",
            },
        )
    if res.status_code != 200:
        raise HTTPException(502, f"Deepgram error {res.status_code}: {res.text[:200]}")

    data = res.json()
    try:
        alt = data["results"]["channels"][0]["alternatives"][0]
        words = [
            TranscribeWord(word=w.get("word", ""), start=w.get("start", 0), end=w.get("end", 0), confidence=w.get("confidence", 0))
            for w in alt.get("words") or []
        ]
        return TranscribeResult(
            success=True,
            transcript=alt.get("transcript", ""),
            confidence=alt.get("confidence"),
            words=words,
            provider="deepgram",
        )
    except (KeyError, IndexError):
        return TranscribeResult(success=True, transcript="", provider="deepgram")


async def transcribe_file(user_id: str, audio: bytes, content_type: str, language: str = "en") -> TranscribeResult:
    """A recording of unknown length: it holds the longest it may be from the account's day, and keeps only what the
    provider measured. An answer that never came stays charged, since the provider may have worked on it."""
    settings = get_settings()
    if not settings.deepgram_api_key:
        raise HTTPException(500, "DEEPGRAM_API_KEY not configured")
    held = math.ceil(len(audio) / LEAST_BYTES_PER_SECOND)
    _hold(user_id, held)
    params = f"model=nova-2&language={language.split('-')[0]}&smart_format=true&{NO_TRAINING}"
    async with http_client(timeout=60.0) as client:
        res = await client.post(
            f"https://api.deepgram.com/v1/listen?{params}",
            content=audio,
            headers={
                "Authorization": f"Token {settings.deepgram_api_key}",
                "Content-Type": _audio_type(content_type),
            },
        )
    if res.status_code != 200:
        give_back(f"audio:{user_id}", held)
        raise HTTPException(502, f"Deepgram error {res.status_code}: {res.text[:200]}")
    data = res.json()
    seconds = (data.get("metadata") or {}).get("duration")
    if isinstance(seconds, (int, float)):
        give_back(f"audio:{user_id}", held - math.ceil(seconds))
    try:
        alt = data["results"]["channels"][0]["alternatives"][0]
        return TranscribeResult(
            success=True,
            transcript=alt.get("transcript", ""),
            confidence=alt.get("confidence"),
            provider="deepgram",
        )
    except (KeyError, IndexError):
        return TranscribeResult(success=True, transcript="", provider="deepgram")


def _resolve_provider(requested: str | None) -> str:
    settings = get_settings()
    if requested in ("deepgram", "whisper"):
        return requested
    env = os.environ.get("STT_PROVIDER", "").lower()
    if env in ("deepgram", "whisper"):
        return env
    if settings.deepgram_api_key:
        return "deepgram"
    if settings.openai_api_key:
        return "whisper"
    return "deepgram"


async def transcribe_json(user_id: str, body: TranscribeJsonRequest) -> TranscribeResult:
    try:
        audio = base64.b64decode(body.audio, validate=False)
    except Exception as exc:
        return TranscribeResult(success=False, error=f"Invalid audio base64: {exc}")

    _hold(user_id, math.ceil(len(audio) / (2 * body.sampleRate)))  # 16-bit mono: its length is known
    provider = _resolve_provider(body.provider)
    language = body.language or "en"

    if provider == "whisper":
        if not get_settings().openai_api_key:
            return TranscribeResult(success=False, error="OPENAI_API_KEY not configured for Whisper")
        text, _ = await transcribe_whisper(audio, sample_rate=body.sampleRate, language=language)
        return TranscribeResult(success=True, transcript=text, provider="whisper")

    return await transcribe_deepgram_pcm(audio, sample_rate=body.sampleRate, language=language)
