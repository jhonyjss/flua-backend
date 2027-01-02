"""Avatar endpoints — speak, tts-whisper, model proxy."""
import base64

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response

from app.core.auth import AuthUser
from app.core.rate_limit import DAY_IS_OVER, rate_limited, spend
from app.schemas.avatar import TtsWhisperRequest, TtsWhisperResult
from app.schemas.speech import SpeakRequest, SpeakResponse
from app.services import tts
from app.services.avatar.model_proxy import fetch_model
from app.services.avatar.tts_whisper import tts_whisper
from app.services.conversation_credits import is_admin

router = APIRouter(prefix="/api/avatar", tags=["avatar"])

# What a learner may have spoken (flueai-app docs/specs/2027-01-01-modelos-e-rotas-ia.md). Providers charge by the
# character, so the day counts characters, over both routes. Admins have neither limit.
SPEAK_TEXT_MAX = 5000
SPEAK_CHARS_PER_DAY = 20_000
SPEAK_TOO_LONG = {"code": "speak_text_too_long", "message": "Texto grande demais para ouvir de uma vez."}
ADMIN_PROVIDERS = {"elevenlabs", "deepgram"}


async def _count_speech(user_id: str, text: str) -> None:
    if not spend(f"speech:{user_id}", len(text), SPEAK_CHARS_PER_DAY) and not await is_admin(user_id):
        raise HTTPException(429, DAY_IS_OVER)


@router.post("/speak", response_model=SpeakResponse)
async def speak(
    body: SpeakRequest,
    user: AuthUser = Depends(rate_limited("tts", max_requests=120, window_seconds=60)),
) -> SpeakResponse:
    if body.ttsProvider == "browser":
        return SpeakResponse(success=True, provider="browser")

    provider, voice = body.ttsProvider, body.voiceId
    too_long, dearer = len(body.text) > SPEAK_TEXT_MAX, provider in ADMIN_PROVIDERS
    if (too_long or dearer) and not await is_admin(user.id):
        if too_long:
            raise HTTPException(422, SPEAK_TOO_LONG)
        provider, voice = "google", tts.FLUA_GOOGLE_VOICE
    await _count_speech(user.id, body.text)
    audio = await tts.synthesize(body.text, provider, voice, body.languageCode)
    return SpeakResponse(
        success=True,
        provider=provider,
        audioBase64=base64.b64encode(audio).decode("ascii"),
    )


@router.post("/tts-whisper", response_model=TtsWhisperResult)
async def tts_whisper_route(
    body: TtsWhisperRequest,
    user: AuthUser = Depends(rate_limited("tts-whisper", max_requests=60, window_seconds=60)),
) -> TtsWhisperResult:
    await _count_speech(user.id, body.text)
    return await tts_whisper(body)


@router.get("/model")
async def model_proxy(
    url: str = Query(..., min_length=1),
    user: AuthUser = Depends(rate_limited("avatar-model", max_requests=30, window_seconds=60)),
) -> Response:
    return await fetch_model(url)
