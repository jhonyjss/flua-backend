"""POST /api/realtime/session — the voice session's ephemeral secret; /session-metrics — its counters;
/learner-transcript — the Transcrição de conferência of a Gemini turn (flueai-app ADR 0003)."""
import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.core.auth import AuthUser
from app.core.config import get_settings
from app.core.rate_limit import rate_limited
from app.schemas.learning import OkResponse
from app.schemas.realtime import (
    LearnerTranscriptResponse,
    RealtimeSessionRequest,
    RealtimeSessionResponse,
    SessionMetricsRequest,
)
from app.services import (
    conversation_credits,
    gemini_live,
    guided_access,
    learner_transcript,
    lesson_timer,
    plantao,
    realtime,
    voice_metrics,
    voice_minutes,
)

router = APIRouter(prefix="/api/realtime", tags=["realtime"])
logger = logging.getLogger(__name__)

MONTH_SPENT = {
    "code": "voice_minutes_exhausted",
    "message": "Seus minutos de aula com a Flua deste mês acabaram. Eles voltam no dia 1º.",
}


async def _guard_guided_lesson(lesson_id: str, user: AuthUser, *, claim: bool = True) -> None:
    """Guided voice lessons: subscribers, or one of a non-subscriber's trial lessons, within the
    lesson's time budget and, for subscribers, the month's minutes. Time is checked first so a spent
    lesson never takes a trial. With claim=False (a lesson already running) nothing is written: a
    non-subscriber passes only for a trial already taken for this lesson."""
    if await conversation_credits.is_admin(user.id):
        return
    time = await lesson_timer.get_status(user.id, lesson_id)
    if time["expiredReason"] == "month":
        raise HTTPException(status_code=403, detail=MONTH_SPENT)
    if time["expired"]:
        raise HTTPException(
            status_code=403,
            detail={"code": "lesson_time_expired", "message": "O tempo desta aula acabou."},
        )
    if claim:
        access = await guided_access.authorize(user.id, lesson_id)
    else:
        access = await guided_access.get_access(user.id, lesson_id)
    if access.can_start and (claim or access.reason != "trial_available"):
        return
    if access.reason == "trial_used":
        raise HTTPException(
            status_code=403,
            detail={
                "code": "guided_trial_used",
                "message": (
                    "Aulas com a Flua são para assinantes. "
                    f"Suas {guided_access.TRIAL_LIMIT} aulas de teste já foram usadas."
                ),
                "trialLessonId": access.trial_lesson_id,
                "trialsUsed": access.trials_used,
                "trialLimit": guided_access.TRIAL_LIMIT,
            },
        )
    raise HTTPException(
        status_code=403,
        detail={"code": "guided_lesson_unavailable", "message": "Não conseguimos liberar a aula agora."},
    )


PLANTAO_FREE_SPENT = {
    "code": "plantao_free_minutes_exhausted",
    "message": "Seus 2 minutos grátis do Plantão acabaram.",
}

async def _guard_plantao(body: RealtimeSessionRequest, user: AuthUser) -> None:
    """Plantão com a Flua: subscribers with minutes left this month, or an account with the free Plantão
    minutes; then the topic's moderation. Access goes first, so a refused account costs no OpenAI call.
    An unreadable account or a moderation out of reach opens nothing (503 plantao_unavailable). A self-harm topic
    gets 422 topic_needs_care (care and the CVV); any other flagged topic 422 topic_refused."""
    try:
        refused = await plantao.refusal(user.id)
        if refused == "month_spent":
            raise HTTPException(status_code=403, detail=MONTH_SPENT)
        if refused == "free_spent":
            raise HTTPException(status_code=403, detail=PLANTAO_FREE_SPENT)
        verdict = await plantao.moderate_topic(body.plantao.topic)
    except plantao.PlantaoUnavailable as err:
        raise HTTPException(status_code=503, detail=plantao.UNAVAILABLE) from err
    if verdict == "needs_care":
        raise HTTPException(status_code=422, detail=plantao.TOPIC_NEEDS_CARE)
    if verdict == "refused":
        raise HTTPException(status_code=422, detail=plantao.TOPIC_REFUSED)


@router.post("/session", response_model=RealtimeSessionResponse)
async def create_session(
    body: RealtimeSessionRequest,
    user: AuthUser = Depends(rate_limited("realtime", max_requests=20, window_seconds=60)),
) -> RealtimeSessionResponse:
    # Free conversation was removed from every plan (2026-11-12): only admins still get it, and the
    # check lives here so a client can't mint OpenAI sessions past the plan by calling the API
    # directly. Lessons spend the month's pool of Flua minutes (voice_minutes); guided lessons also
    # keep their own per-lesson budget (lesson_timer).
    if body.mode == "free_practice":
        status = await conversation_credits.get_status(user.id)
        if not conversation_credits.can_converse(status):
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "conversation_not_available",
                    "message": "A conversa livre com a Flua não faz mais parte dos planos.",
                    "planLevel": status.get("planLevel"),
                    "expired": status.get("expired"),
                },
            )
    if body.mode == "guided_lesson":
        await _guard_guided_lesson(body.lessonId, user)
    if body.mode == "lesson" and (await voice_minutes.get_status(user.id))["expired"]:
        raise HTTPException(status_code=403, detail=MONTH_SPENT)
    if body.mode == "plantao":
        await _guard_plantao(body, user)
    # Access and time are checked above, before the provider: Gemini opens no gap in the plans.
    if realtime.choose_provider(body, user) == "gemini":
        try:
            result = await gemini_live.create_session(body, user)
        except HTTPException as err:
            if body.mode != "plantao":  # the guided lesson has no reserve (ADR 0002)
                raise
            # ADR 0004: the Plantão opens on OpenAI. The switch happens here, at the opening, never mid-session.
            logger.warning("[Realtime] reserve provider=openai mode=plantao: no gemini token (%s)", err.status_code)
            result = await realtime.create_session(body, user=user)
    else:
        result = await realtime.create_session(body, user=user)
    if body.mode == "plantao" and result.get("clientSecret"):
        await plantao.trace_session(user.id, body.plantao, result.get("provider", "openai"), result["model"])
    return RealtimeSessionResponse(success=True, **result)


@router.post("/session-metrics", response_model=OkResponse, status_code=201)
async def save_session_metrics(
    body: SessionMetricsRequest,
    # One row per session: a few a minute leave room for quick restarts, not for a loop.
    user: AuthUser = Depends(rate_limited("realtime_metrics", max_requests=6, window_seconds=60)),
) -> OkResponse:
    """One row of counters per voice session, sent once by the client when it ends."""
    await voice_metrics.save(user.id, body)
    return OkResponse()


@router.post("/learner-transcript", response_model=LearnerTranscriptResponse)
async def learner_transcript_route(
    request: Request,
    lessonId: str = Query(..., min_length=1, max_length=64, pattern=r"^[a-z0-9-]+$"),
    user: AuthUser = Depends(rate_limited("learner_transcript", max_requests=60, window_seconds=60)),
) -> LearnerTranscriptResponse:
    """The learner's turn transcribed apart from Gemini (flueai-app ADR 0003). Body: the turn's PCM (16 kHz,
    16-bit mono), up to 15 s. Only for an account Gemini is on for, with the same access as the lesson."""
    settings = get_settings()
    if not settings.gemini_api_key or user.id.lower() not in settings.gemini_live_users:
        raise HTTPException(
            status_code=403,
            detail={"code": "gemini_not_enabled", "message": "Esta conta não usa o Gemini."},
        )
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > learner_transcript.MAX_PCM_BYTES:
        raise HTTPException(413, "Áudio grande demais")
    pcm = bytearray()
    async for chunk in request.stream():
        pcm.extend(chunk)
        if len(pcm) > learner_transcript.MAX_PCM_BYTES:
            raise HTTPException(413, "Áudio grande demais")
    if not pcm or len(pcm) % 2:
        raise HTTPException(422, "Áudio vazio ou cortado")
    await _guard_guided_lesson(lessonId, user, claim=False)
    text = await learner_transcript.transcribe(pcm, user)
    return LearnerTranscriptResponse(text=text)
