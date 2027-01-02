"""Schemas for /api/voice/* endpoints."""
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from app.schemas.bounds import Phrase, last

VoiceEngine = Literal["realtime", "pipeline", "pipeline-premium"]


class VoiceChatMessage(BaseModel):
    role: Literal["user", "assistant", "system", "developer"] = "user"
    content: str = ""


class VoiceChatRequest(BaseModel):
    """The model and the length of the answer are the server's: `model` and `maxTokens` from a client are ignored."""
    messages: Annotated[list[VoiceChatMessage], last(40)] = []
    level: Literal["beginner", "intermediate", "advanced"] = "beginner"
    scenario: Phrase = "english-tutor"
    language: Literal["en", "es"] = "en"
    lessonContext: str = ""
    studentName: Phrase = ""


class VoiceChatResult(BaseModel):
    reply: str = ""


class VoiceUsagePostRequest(BaseModel):
    minutes: float = Field(ge=0, le=120)
    engine: VoiceEngine = "realtime"


class VoiceUsagePostResult(BaseModel):
    ok: bool = True
    minutes: float = 0


class VoiceUsageGetResult(BaseModel):
    used_minutes: float = 0
