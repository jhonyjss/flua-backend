"""The app's progress contract (flueai-app docs/backend-contract.md, routes 3.1, 3.3, 3.4)."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, SerializerFunctionWrapHandler, model_serializer

# route_event: one event of "Rotas com a Flua" (flueai-app docs/rotas/02-progresso-e-fala-no-backend.md).
SessionKind = Literal["lesson", "checkpoint", "review", "practice", "voice_lesson", "route_event"]


class Attempt(BaseModel):
    exerciseId: str = Field(min_length=1, max_length=80)
    conceptId: str = Field(min_length=1, max_length=80)
    correct: bool
    usedHint: bool = False


class SessionResultRequest(BaseModel):
    client: Literal["app", "web"] = "app"
    contentVersion: str = Field(min_length=1, max_length=20)
    activityId: str = Field(min_length=1, max_length=64)
    kind: SessionKind
    completedAt: datetime
    origin: Literal["normal", "pre_signup"] = "normal"
    attempts: list[Attempt] = Field(default_factory=list, max_length=100)


class SessionOutcome(BaseModel):
    xpAwarded: int
    firstTryCorrect: int
    mainTotal: int
    passed: bool | None = None
    unlockedActivityId: str | None = None
    newAchievementIds: list[str] = []
    streakIncremented: bool
    # Route events only: the stamp the event has on the account after this session.
    stamp: Literal["silver", "gold"] | None = None


class AppProfile(BaseModel):
    fullName: str | None = None
    dailyGoalXp: Literal[20, 40, 60] = 20
    motivation: Literal["daily", "travel", "work"] = "daily"


class XpTotals(BaseModel):
    total: int
    today: int


class StreakState(BaseModel):
    current: int
    longest: int
    lastPracticeDay: str | None = None


class AchievementOwned(BaseModel):
    id: str
    unlockedAt: str | None = None


class TrackState(BaseModel):
    completedActivityIds: list[str]
    currentActivityId: str | None = None


class RouteTrackState(TrackState):
    # Best stamp per event id.
    stamps: dict[str, Literal["silver", "gold"]] = {}


class Tracks(BaseModel):
    fundamentals: TrackState
    travel: RouteTrackState
    # Only for an app that studies Spanish: for every other one the answer has no such key.
    spanish: TrackState | None = None

    @model_serializer(mode="wrap")
    def _without_absent_track(self, handler: SerializerFunctionWrapHandler) -> dict:
        data = handler(self)
        if self.spanish is None:
            data.pop("spanish", None)
        return data


class Summary(BaseModel):
    profile: AppProfile
    xp: XpTotals
    streak: StreakState
    achievements: list[AchievementOwned]
    reviewsDue: int
    tracks: Tracks
    serverDay: str


class SessionResult(BaseModel):
    replayed: bool
    result: SessionOutcome
    summary: Summary


class DueConcept(BaseModel):
    conceptId: str
    dueDay: str
    stage: int
