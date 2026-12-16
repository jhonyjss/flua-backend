"""Public battle contract. In particular, a playable question has no grading fields."""
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

Round = Annotated[int, Field(strict=True, ge=1, le=6)]
Choice = Annotated[int, Field(strict=True, ge=0, le=2)]
Invite = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Category = Literal["grammar", "vocabulary"]
Level = Literal["A1", "A2", "B1", "B2", "C1", "C2"]


class JoinRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    invite: Invite


class AnswerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    round: Round
    choice: Choice


class Question(BaseModel):
    round: Round
    category: Category
    prompt: str
    sentence: str
    options: list[str] = Field(min_length=3, max_length=3)


class Reveal(Question):
    mine: Choice
    theirs: Choice
    correct: Choice
    explanation: str


class Battle(BaseModel):
    id: UUID
    level: Level
    status: Literal["waiting", "paired", "completed", "expired"]
    expires_at: datetime
    invite: Invite | None
    answered: int = Field(ge=0, le=6)
    question: Question | None
    revealed: list[Reveal] = Field(max_length=6)
    points_earned: Literal[0, 10, 20] | None


class Season(BaseModel):
    level: Level
    season: str = Field(pattern=r"^\d{4}-\d{2}$")


class BattleSummary(Season):
    points: int
    position: int | None
    remaining: int = Field(ge=0, le=3)
    battle: Battle | None


class Entry(BaseModel):
    position: int
    alias: str
    points: int
    me: bool


class BattleRanking(Season):
    entries: list[Entry]
