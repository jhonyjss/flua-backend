"""Plantão com a Flua (app only). The session itself is minted by POST /api/realtime/session."""
import logging

from fastapi import APIRouter, Depends, HTTPException, Response

from app.core.auth import AuthUser, get_current_user
from app.core.rate_limit import rate_limited
from app.schemas.plantao import (
    PlantaoContext,
    PlantaoHeartbeat,
    PlantaoSummary,
    PlantaoSummaryRequest,
    PlantaoTime,
)
from app.services import plantao

router = APIRouter(prefix="/api/plantao", tags=["plantao"])
logger = logging.getLogger(__name__)

# A summary per finished Plantão (each one a model call); a beat every 15 s, plus status reads and resends.
summary_guard = rate_limited("plantao_summary", max_requests=6, window_seconds=60)
heartbeat_guard = rate_limited("plantao_heartbeat", max_requests=12, window_seconds=60)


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
        lastLevel=ctx.last_level,
        lastTopic=ctx.last_topic,
        lastTopics=ctx.last_topics,
    )


@router.post("/summaries", response_model=PlantaoSummary, responses={204: {"description": "Too short: no summary"}})
async def summaries(body: PlantaoSummaryRequest, user: AuthUser = Depends(summary_guard)):
    """The Resumo do Plantão of a finished session. 204 when the learner said less than two lines; the same
    session again returns the kept summary. 422 unknown_session: this account spent no time in that Plantão;
    422 topic_refused: the moderation refused the topic (both: drop the text). 503: nothing kept, send again.
    Every answer leaves one log line with its status and code, never the topic, the turns or the summary."""

    def outcome(status: int, code: str = "-") -> None:
        logger.info(
            "plantao summary: status=%s code=%s user=%s session=%s learner_turns=%s",
            status, code, user.id, body.sessionId, plantao.learner_turns(body),
        )

    try:
        summary = await plantao.summarize(user.id, body)
    except plantao.SummaryRefused as err:
        outcome(422, err.detail["code"])
        raise HTTPException(422, err.detail) from err
    except plantao.SummaryUnavailable as err:
        outcome(503, plantao.SUMMARY_UNAVAILABLE["code"])
        raise HTTPException(503, plantao.SUMMARY_UNAVAILABLE) from err
    if summary is None:
        outcome(204)
        return Response(status_code=204)
    outcome(200)
    return PlantaoSummary(**summary)


@router.post("/heartbeat", response_model=PlantaoTime)
async def heartbeat(body: PlantaoHeartbeat, user: AuthUser = Depends(heartbeat_guard)) -> PlantaoTime:
    """One beat of a Plantão (every ~15 s): spends the time and says what is left and why it ended.
    503 plantao_unavailable: the account's budget could not be read or spent, nothing counted; send it again."""
    try:
        time = await plantao.add_time(user.id, str(body.sessionId), body.deltaSeconds, body.heartbeatId)
    except plantao.PlantaoUnavailable as err:
        raise HTTPException(503, plantao.UNAVAILABLE) from err
    return PlantaoTime(**time)
