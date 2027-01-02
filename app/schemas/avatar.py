"""Schemas for extended /api/avatar/* endpoints."""
from pydantic import BaseModel, Field

from app.schemas.bounds import LanguageTag, VoiceId


class TtsWhisperRequest(BaseModel):
    text: str = Field(min_length=1, max_length=5000)
    voiceId: VoiceId = "alloy"
    languageCode: LanguageTag = "en-US"


class TtsWhisperResult(BaseModel):
    success: bool
    audioBase64: str = ""
    words: list[str] = []
    wtimes: list[float] = []
    wdurations: list[float] = []
    provider: str = "openai"
    error: str | None = None
