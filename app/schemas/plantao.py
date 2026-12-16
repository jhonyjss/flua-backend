from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

PlantaoLevel = Literal["starting", "basic", "intermediate", "advanced"]


class PlantaoContext(BaseModel):
    """What the app's central tab button opens, and what the Plantão form shows."""

    destination: Literal["form", "plans"]
    # The one-time free minutes left, for accounts without a subscription; None for subscribers and admins.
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


class PlantaoTurn(BaseModel):
    speaker: Literal["learner", "flua"]
    text: str = Field(max_length=2000)


class PlantaoSummaryRequest(BaseModel):
    """The text of a finished Plantão, sent once for its summary (and again by the app's queue when the
    answer is lost). The server keeps the summary and drops the turns."""

    sessionId: UUID
    topic: str = Field(min_length=1, max_length=120)
    language: Literal["en", "pt"]
    level: PlantaoLevel
    turns: list[PlantaoTurn] = Field(max_length=400)


class PlantaoSummary(BaseModel):
    """A Resumo do Plantão, in Portuguese: what was talked about, where it stopped, what comes next, and the
    errors that repeat."""

    topics: list[str]
    reached: str
    nextTopics: list[str]
    recurringErrors: list[str]
    # Older summaries have no open question. Never keep a verbatim transcript here.
    pendingQuestion: str | None = Field(default=None, max_length=180)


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
