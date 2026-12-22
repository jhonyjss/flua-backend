"""Two fixed public clips. No learner text or installation identity is sent to TTS."""
import asyncio
from time import monotonic
from typing import Literal

from fastapi import APIRouter, HTTPException, Response

from app.core.config import get_settings
from app.services import plantao_audio

router = APIRouter(prefix="/api/first-conversation")
_LINES = {
    "welcome": "Oi, eu sou a Flua! Vamos falar inglês? Aqui você pode errar à vontade.",
    "goal": "Me conta, pra que você quer aprender inglês?",
}
# Single flight per phrase and worker, including a cooldown on failure.
_locks = {key: asyncio.Lock() for key in _LINES}
_cache: dict[str, bytes] = {}
_retry_after: dict[str, float] = {}


@router.get("/greeting/{line}.wav")
async def greeting(line: Literal["welcome", "goal"]):
    if not get_settings().first_conversation_enabled:
        raise HTTPException(404)
    async with _locks[line]:
        if line not in _cache:
            if _retry_after.get(line, 0) > monotonic():
                raise HTTPException(503)
            _retry_after[line] = monotonic() + 300
            try:
                wav = await asyncio.wait_for(plantao_audio._kore(_LINES[line], "Brazilian Portuguese"), 20)
                if not 44 < len(wav) <= plantao_audio.MAX_WAV or wav[:4] != b"RIFF" or wav[8:12] != b"WAVE":
                    raise ValueError("invalid clip")
                _cache[line] = wav
            except Exception:
                raise HTTPException(503, "Áudio indisponível.") from None
    return Response(_cache[line], media_type="audio/wav", headers={"Cache-Control": "public, max-age=86400"})
