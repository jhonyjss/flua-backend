"""Pydantic request/response schemas for the speech correction API."""
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, model_validator

MAX_AUDIO_BASE64 = 2_666_668  # 2 MB of audio


class SpeechCorrectionRequest(BaseModel):
    """No `audio_url`: the server would download whatever address a client names."""
    audio_base64: str | None = Field(None, max_length=MAX_AUDIO_BASE64)
    raw_transcription: str | None = Field(None, max_length=2000)
    expected_sentence: str | None = Field(None, max_length=500)
    lesson_vocabulary: list[Annotated[str, StringConstraints(max_length=200)]] | None = Field(None, max_length=100)
    lesson_id: str | None = Field(None, max_length=200)

    @model_validator(mode="after")
    def require_audio_or_transcript(self) -> "SpeechCorrectionRequest":
        if not self.raw_transcription and not self.audio_base64:
            raise ValueError("Provide raw_transcription or audio_base64")
        return self


CorrectionReason = Literal[
    "expected_sentence_context",
    "lesson_vocabulary",
    "dictionary_match",
    "asr_shorthand",
    "contraction_normalization",
    "unchanged_low_confidence",
]


class CorrectionDetail(BaseModel):
    from_word: str = Field(alias="from")
    to: str
    reason: CorrectionReason
    score: float | None = None

    model_config = {"populate_by_name": True}


class SpeechCorrectionResponse(BaseModel):
    raw_transcription: str
    corrected_transcription: str
    expected_sentence: str | None = None
    score: float | None = None
    corrections: list[CorrectionDetail] = Field(default_factory=list)
    feedback: str = ""
    missing_words: list[str] = Field(default_factory=list)
    incorrect_words: list[str] = Field(default_factory=list)
