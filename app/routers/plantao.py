"""Plantão com a Flua (app only). The session itself is minted by POST /api/realtime/session."""
import logging
from collections.abc import Callable, Coroutine
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field

from app.core.auth import AuthUser, get_current_user
from app.core.rate_limit import rate_limited
from app.routers.private_voice import PrivateVoiceRoute
from app.schemas.plantao import (
    PlantaoContext,
    PlantaoFinish,
    PlantaoHeartbeat,
    PlantaoHistory,
    PlantaoSummaryRequest,
    PlantaoSummaryResponse,
    PlantaoTarget,
    PlantaoTime,
)
from app.services import plantao, plantao_media, plantao_ticket, plantao_wallet

router = APIRouter(prefix="/api/plantao", tags=["plantao"])
logger = logging.getLogger(__name__)

# A summary per finished Plantão (each one a model call); a beat every 15 s, plus status reads and resends.
summary_guard = rate_limited("plantao_summary", max_requests=6, window_seconds=60)
history_guard = rate_limited("plantao_history", max_requests=30, window_seconds=60)
# These two also serve a blocked account: the beat ends its Plantão, and finish returns the unused time.
heartbeat_guard = rate_limited("plantao_heartbeat", max_requests=12, window_seconds=60, allow_blocked=True)
finish_guard = rate_limited("plantao_finish", max_requests=12, window_seconds=60, allow_blocked=True)


@router.get("/context", response_model=PlantaoContext)
async def context(
    response: Response, walletVersion: Literal["1"] | None = None, targetLanguage: PlantaoTarget = "en",
    user: AuthUser = Depends(get_current_user),
) -> PlantaoContext:
    """What the central tab button opens (the form or Planos) and what the form shows."""
    headers = {"Cache-Control": "private, no-store"}
    response.headers.update(headers)
    try:
        ctx = (await plantao_wallet.context(user, targetLanguage) if walletVersion
               else await plantao.get_context(user.id, user.email, targetLanguage))
    except plantao.PlantaoUnavailable as err:
        raise HTTPException(503, plantao.UNAVAILABLE, headers=headers) from err
    return PlantaoContext(
        targetLanguage=targetLanguage, destination=ctx.destination,
        freeSecondsRemaining=ctx.free_seconds_remaining,
        monthSecondsRemaining=ctx.month_seconds_remaining,
        lastLevel=ctx.last_level,
        lastTopic=ctx.last_topic,
        lastTopics=ctx.last_topics,
    )


@router.get("/history", response_model=PlantaoHistory)
async def history(
    response: Response, targetLanguage: PlantaoTarget = "en", user: AuthUser = Depends(history_guard),
) -> PlantaoHistory:
    """The signed-in learner's last 30 summaries. Missing measurements are null, not zero."""
    headers = {"Cache-Control": "private, no-store"}
    response.headers.update(headers)
    try:
        return await plantao.history(user.id, targetLanguage)
    except plantao.PlantaoUnavailable as err:
        raise HTTPException(503, {"code": "plantao_history_unavailable"}, headers=headers) from err


async def _account(request: Request) -> str:
    """The account of a request the schema refused (its auth already passed: dependencies run first), or "-"."""
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    try:
        return (await get_current_user(HTTPAuthorizationCredentials(scheme=scheme, credentials=token))).id
    except Exception:
        return "-"


def _refused_body(err: RequestValidationError) -> tuple[str, int, str]:
    """(session id, learner lines, where the body broke the schema) of a refused summary. Never the text: the session
    id only when it is a UUID, the places as field paths and error types, never the values."""
    body = err.body if isinstance(err.body, dict) else {}
    try:
        session = str(UUID(str(body.get("sessionId"))))
    except ValueError:
        session = "-"
    turns = body.get("turns") if isinstance(body.get("turns"), list) else []
    learner = sum(
        1 for t in turns if isinstance(t, dict) and t.get("speaker") == "learner" and str(t.get("text") or "").strip()
    )
    places = ",".join(f"{'.'.join(map(str, e['loc']))}:{e['type']}" for e in err.errors()[:5])
    return session, learner, places


class _SummaryRoute(APIRoute):
    """The summaries route also logs the 422 of a body the schema refuses (review of 2026-12-11): the app drops that
    text for good, and FastAPI answers it before the handler runs."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def logged(request: Request) -> Response:
            try:
                response = await handler(request)
            except RequestValidationError as err:
                session, learner, places = _refused_body(err)
                logger.info(
                    "plantao summary: status=422 code=invalid_request user=%s session=%s learner_turns=%s errors=%s",
                    await _account(request), session, learner, places,
                )
                # FastAPI otherwise echoes the rejected input, potentially a whole conversation.
                raise HTTPException(422, {"code": "invalid_request"},
                                    headers={"Cache-Control": "no-store"}) from None
            except HTTPException as err:
                err.headers = {**(err.headers or {}), "Cache-Control": "no-store"}
                raise
            response.headers["Cache-Control"] = "no-store"
            return response

        return logged


async def summaries(body: PlantaoSummaryRequest, user: AuthUser = Depends(summary_guard)):
    """The Resumo do Plantão of a finished session. 204 when the learner said less than two lines; the same
    session again returns the kept summary. Claimed firstConversation sessions need just one learner turn.
    422 unknown_session: this account spent no time in that Plantão;
    422 topic_refused: the moderation refused the topic (both: drop the text). 503: nothing kept, send again.
    422 no_summary: the learner showed distress, so nothing is summarized nor kept. The first conversation gets a 204
    instead: its screen would offer to try a 422 again.
    includeAssessment adds a transient practice card when there is enough evidence. A retry for the same
    topic, language and level may regenerate that card twice within 30 minutes of the summary being saved.
    This may fill missing category counts for a verified replay. The learning notes never change.
    Every answer leaves one log line with its status and code, never the topic, the turns or the summary. The line of a
    no_summary names nobody: the session beside it would tie the account to the distress."""

    def outcome(status: int, code: str = "-") -> None:
        logger.info(
            "plantao summary: status=%s code=%s user=%s session=%s learner_turns=%s",
            status, code, user.id, body.sessionId, plantao.learner_turns(body),
        )

    try:
        summary = await plantao.summarize(user.id, body)
    except plantao.SummaryRefused as err:
        if err.detail is plantao.NO_SUMMARY:
            logger.info("plantao summary: status=- code=- user=- session=- learner_turns=-")
            if body.firstConversation:
                return Response(status_code=204)
        else:
            outcome(422, err.detail["code"])
        raise HTTPException(422, err.detail) from err
    except plantao.SummaryUnavailable as err:
        outcome(503, plantao.SUMMARY_UNAVAILABLE["code"])
        raise HTTPException(503, plantao.SUMMARY_UNAVAILABLE) from err
    if summary is None:
        outcome(204)
        return Response(status_code=204)
    outcome(200)
    return PlantaoSummaryResponse(**summary)


router.add_api_route(
    "/summaries", summaries, methods=["POST"], response_model=PlantaoSummaryResponse,
    response_model_exclude_unset=True,
    responses={204: {"description": "No summary: too short, or a first conversation that leaves none"}}, route_class_override=_SummaryRoute,
)


@router.post("/heartbeat", response_model=PlantaoTime)
async def heartbeat(body: PlantaoHeartbeat, response: Response, user: AuthUser = Depends(heartbeat_guard)) -> PlantaoTime:
    """One beat of a Plantão (every ~15 s): spends the time and says what is left and why it ended.
    503 plantao_unavailable: the account's budget could not be read or spent, nothing counted; send it again.
    A blocked account's beat counts and answers "time is over" (a 403 would leave the Plantão running)."""
    try:
        if body.walletVersion:
            response.headers.update(plantao_wallet.PRIVATE)
            time = await plantao_wallet.time(user, str(body.sessionId), body)
            if user.blocked and not time["expired"]:
                time = await plantao_wallet.time(user, str(body.sessionId))
            if user.blocked or time["expired"]:
                await plantao_media.close_session(user.id, str(body.sessionId))
        else:
            time = await plantao.add_time(user.id, str(body.sessionId), body.deltaSeconds, body.heartbeatId)
    except plantao.PlantaoUnavailable as err:
        raise HTTPException(503, plantao.UNAVAILABLE, headers=plantao_wallet.PRIVATE) from err
    if user.blocked:
        time |= {"remainingSeconds": 0, "limitedBy": "session", "expired": True, "expiredReason": "session",
                 "isUnlimited": False}
    return PlantaoTime(**time)


@router.post("/finish", response_model=PlantaoTime)
async def finish(
    body: PlantaoFinish, response: Response, user: Annotated[AuthUser, Depends(finish_guard)],
) -> PlantaoTime:
    """Close a wallet session once, returning unused time to its original buckets."""
    response.headers.update(plantao_wallet.PRIVATE)
    try:
        time = await plantao_wallet.time(user, str(body.sessionId))
        await plantao_media.close_session(user.id, str(body.sessionId))
    except plantao.PlantaoUnavailable as err:
        raise HTTPException(503, plantao.UNAVAILABLE, headers=plantao_wallet.PRIVATE) from err
    return PlantaoTime(**time)


class MediaOffer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ticket: str = Field(min_length=5, max_length=plantao_ticket.MAX_TICKET, repr=False)
    sdpOffer: str = Field(min_length=6, max_length=65536, pattern=r"^v=0\r?\n", repr=False)


async def connection(
    body: MediaOffer, response: Response,
    user: Annotated[AuthUser, Depends(rate_limited("plantao_connect", max_requests=12, window_seconds=60))],
) -> dict:
    response.headers.update(plantao_wallet.PRIVATE)
    try:
        answer = await plantao_media.negotiate(user, body.ticket, body.sdpOffer)
    except plantao.PlantaoUnavailable:
        raise HTTPException(503, plantao.UNAVAILABLE, headers=plantao_wallet.PRIVATE) from None
    return {"sdpAnswer": answer}


router.add_api_route("/connection", connection, methods=["POST"], route_class_override=PrivateVoiceRoute)


@router.websocket("/live")
async def live(websocket: WebSocket):
    await plantao_media.relay(websocket)
