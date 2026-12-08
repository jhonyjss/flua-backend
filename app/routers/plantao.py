"""Plantão com a Flua (app only). The session itself is minted by POST /api/realtime/session."""
from fastapi import APIRouter, Depends, HTTPException

from app.core.auth import AuthUser, get_current_user
from app.schemas.plantao import PlantaoContext
from app.services import plantao

router = APIRouter(prefix="/api/plantao", tags=["plantao"])


@router.get("/context", response_model=PlantaoContext)
async def context(user: AuthUser = Depends(get_current_user)) -> PlantaoContext:
    """What the central tab button opens (the form or Planos) and what the form shows."""
    try:
        ctx = await plantao.get_context(user.id)
    except plantao.PlantaoUnavailable as err:
        raise HTTPException(503, plantao.UNAVAILABLE) from err
    return PlantaoContext(
        destination=ctx.destination,
        freeSecondsRemaining=ctx.free_seconds_remaining,
        monthSecondsRemaining=ctx.month_seconds_remaining,
        lastLevel=None,
        lastTopic=None,
        lastTopics=[],
    )
