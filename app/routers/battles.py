"""Mobile communication battles. The invite stays in the body, never a logged URL."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response

from app.core.auth import AuthUser
from app.core.rate_limit import rate_limited
from app.schemas.battles import (
    AnswerRequest,
    Battle,
    BattleRanking,
    BattleSummary,
    JoinRequest,
)
from app.services import battles


def _private(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(prefix="/api/battles", tags=["battles"], dependencies=[Depends(_private)])
_read = rate_limited("battle_read", max_requests=90, window_seconds=60)
_match = rate_limited("battle_match", max_requests=12, window_seconds=60)
_answer = rate_limited("battle_answer", max_requests=45, window_seconds=60)


@router.get("")
async def summary(user: Annotated[AuthUser, Depends(_read)]) -> BattleSummary:
    return await battles.run(user.id, "summary", BattleSummary)


@router.get("/ranking")
async def ranking(user: Annotated[AuthUser, Depends(_read)]) -> BattleRanking:
    return await battles.run(user.id, "ranking", BattleRanking)


@router.post("/find")
async def find(user: Annotated[AuthUser, Depends(_match)]) -> Battle:
    return await battles.run(user.id, "find")


@router.post("/join")
async def join(body: JoinRequest, user: Annotated[AuthUser, Depends(_match)]) -> Battle:
    return await battles.run(user.id, "join", invite=body.invite)


@router.get("/{battle_id}")
async def get(battle_id: UUID, user: Annotated[AuthUser, Depends(_read)]) -> Battle:
    return await battles.run(user.id, "get", id=str(battle_id))


@router.post("/{battle_id}/answer")
async def answer(battle_id: UUID, body: AnswerRequest, user: Annotated[AuthUser, Depends(_answer)]) -> Battle:
    return await battles.run(user.id, "answer", id=str(battle_id), **body.model_dump())
