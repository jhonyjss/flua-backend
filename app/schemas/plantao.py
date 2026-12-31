from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field, StrictBool, StringConstraints, model_validator

PlantaoTarget = Literal["en", "es", "pt"]
# The language guiding a Plantão: the one being learned (immersion) or the one the learner already speaks.
PlantaoGuidance = Literal["en", "es", "pt"]
_GUIDANCE: dict[str, tuple[str, ...]] = {"en": ("en", "pt"), "es": ("es", "pt"), "pt": ("pt", "en")}
CorrectionMode = Literal["free", "teacher", "intensive", "review"]
PlantaoLevel = Literal["starting", "basic", "intermediate", "advanced"]
WalletVersion = Annotated[int, Field(strict=True, ge=1, le=1)]


def require_guidance(target: str, language: str) -> None:
    """A pair no Plantão has is refused (422), never opened in another language."""
    if language not in _GUIDANCE[target]:
        raise ValueError("language cannot guide this targetLanguage")


class PlantaoContext(BaseModel):
    """What the app's central tab button opens, and what the Plantão form shows."""

    targetLanguage: PlantaoTarget = "en"
    destination: Literal["form", "plans"]
    # Legacy: free minutes for non-subscribers. In wallet v1: all available time outside the monthly
    # allowance (including packs). The wallet endpoint provides the breakdown. None for admins.
    freeSecondsRemaining: int | None
    # The month's pool of Flua minutes left, for subscribers; None for everyone else.
    monthSecondsRemaining: int | None
    lastLevel: PlantaoLevel | None
    lastTopic: str | None
    lastTopics: list[str]


class PlantaoHeartbeat(BaseModel):
    """Seconds of one Plantão since the last beat. The app sends one beat at a time and resends a lost one
    with the same id, which counts once."""

    sessionId: UUID
    deltaSeconds: int = Field(ge=0, le=600)
    heartbeatId: str = Field(min_length=1, max_length=64)
    walletVersion: WalletVersion | None = None
    connected: StrictBool = False


class PlantaoFinish(BaseModel):
    sessionId: UUID
    walletVersion: WalletVersion


class PlantaoTurn(BaseModel):
    speaker: Literal["learner", "flua"]
    text: str = Field(max_length=2000)


class PlantaoSummaryRequest(BaseModel):
    """The text of a finished Plantão, sent once for its summary (and again by the app's queue when the
    answer is lost). The server keeps the summary and drops the turns."""

    sessionId: UUID
    topic: str = Field(min_length=1, max_length=120)
    language: PlantaoGuidance
    targetLanguage: PlantaoTarget = "en"
    level: PlantaoLevel
    turns: list[PlantaoTurn] = Field(max_length=400)
    includeAssessment: StrictBool = False
    firstConversation: StrictBool = False
    correctionMode: CorrectionMode = "teacher"

    @model_validator(mode="after")
    def _guidance(self) -> "PlantaoSummaryRequest":
        require_guidance(self.targetLanguage, self.language)
        return self


Phrase = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=140)]
Tip = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=180)]


class PlantaoHighlight(BaseModel):
    phrase: Phrase
    tip: Tip


class PlantaoExercise(BaseModel):
    question: Tip
    options: list[Phrase] = Field(min_length=3, max_length=3)
    answer: int = Field(strict=True, ge=0, le=2)


class CorrectionDraft(BaseModel):
    category: Literal["grammar", "vocabulary", "expression"]
    said: Phrase
    natural: Phrase
    tip: Tip
    exercise: PlantaoExercise


class PlantaoCorrection(CorrectionDraft):
    audioToken: str = Field(min_length=1)


class PlantaoAssessment(BaseModel):
    """Ephemeral, only in the authenticated response. Never part of a stored summary."""

    highlight: PlantaoHighlight | None
    nextStep: Tip
    corrections: list[PlantaoCorrection] = Field(max_length=3)


class PlantaoSummary(BaseModel):
    """A summary in the learner's support language: what was talked about, where it stopped, what comes next, and the
    errors that repeat."""

    topics: list[str]
    reached: str
    nextTopics: list[str]
    recurringErrors: list[str]
    # Older summaries have no open question. Never keep a verbatim transcript here.
    pendingQuestion: str | None = Field(default=None, max_length=180)


class PlantaoSummaryResponse(PlantaoSummary):
    assessment: PlantaoAssessment | None = None


class AssessmentCounts(BaseModel):
    grammar: int = Field(strict=True, ge=0, le=3)
    vocabulary: int = Field(strict=True, ge=0, le=3)
    expression: int = Field(strict=True, ge=0, le=3)


class PlantaoHistoryItem(BaseModel):
    sessionId: UUID
    createdAt: AwareDatetime
    topic: str = Field(max_length=120)
    level: PlantaoLevel
    language: PlantaoGuidance
    targetLanguage: PlantaoTarget = "en"
    correctionMode: CorrectionMode | None
    seconds: int | None
    learnerTurns: int | None
    counts: AssessmentCounts | None
    reached: str
    nextTopics: list[str]
    recurringErrors: list[str]


class PlantaoHistory(BaseModel):
    items: list[PlantaoHistoryItem] = Field(max_length=30)


class PlantaoTime(BaseModel):
    """What is left of this Plantão: the smaller of its 10 minutes and the month's minutes (subscribers) or
    the free minutes (accounts without a subscription)."""

    limitSeconds: int
    consumedSeconds: int
    remainingSeconds: int
    # Which budget remainingSeconds comes from (the one that ends the Plantão when it reaches 0); None for
    # admins. The app's countdown can reach 0 before the server answers: this says why it ended.
    limitedBy: Literal["session", "month", "free"] | None
    expired: bool
    # Which budget ran out: this Plantão's 10 minutes, the month's minutes, or the free minutes.
    expiredReason: Literal["session", "month", "free"] | None
    # Admins: no limit; the app does not count down.
    isUnlimited: bool
    # The streak, on the beat that takes this Plantão past two minutes (the study day is marked then).
    streak: int | None
