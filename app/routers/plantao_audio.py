"""On-demand playback of an assessed phrase. Never opens a live call or charges a heartbeat."""
import asyncio
from hashlib import sha256

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.auth import AuthUser
from app.core.rate_limit import check_rate_limit, rate_limited
from app.services import plantao_audio

router = APIRouter(prefix="/api/plantao", tags=["plantao"])
audio_guard = rate_limited("plantao_audio", max_requests=8, window_seconds=60)


class Phrase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    natural: str = Field(min_length=1, max_length=140)
    audioToken: str = Field(min_length=1, max_length=160)


@router.post("/correction-audio")
async def correction_audio(request: Request, response: Response, user: AuthUser = Depends(audio_guard)):
    # Do not reflect the phrase or grant in FastAPI's default validation errors.
    try:
        phrase = Phrase.model_validate_json(await request.body())
    except ValidationError:
        raise HTTPException(422, "Frase inválida.") from None
    session = plantao_audio.authorized_session(user.id, phrase.audioToken, phrase.natural)
    if not session:
        raise HTTPException(403, "Esta frase não está mais disponível.")
    # Replay normally uses the clip already held by the device. Allow one extra request after a failure.
    key = sha256(phrase.audioToken.encode()).hexdigest()
    if not check_rate_limit(f"plantao_clip:{key}", max_requests=2, window_seconds=plantao_audio.TOKEN_TTL):
        raise HTTPException(429, "Limite de tentativas desta frase atingido.")
    try:
        clip = await asyncio.wait_for(plantao_audio.render_clip(user.id, session, phrase.natural), timeout=23)
    except Exception:
        raise HTTPException(503, "Não foi possível ouvir a frase agora.") from None
    response.headers["Cache-Control"] = "private, no-store"
    return {"audio": clip}
