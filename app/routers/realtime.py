"""POST /api/realtime/session — the voice session's ephemeral secret; /session-metrics — its counters;
/learner-transcript — the Transcrição de conferência of a Gemini turn (flueai-app ADR 0003)."""
import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from app.core.auth import AuthUser
from app.core.config import get_settings
from app.core.rate_limit import rate_limited
from app.routers.private_voice import PrivateVoiceRoute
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
    plan_language,
    plantao,
    plantao_ticket,
    plantao_wallet,
    realtime,
    site_lessons,
    voice_metrics,
    voice_minutes,
)
from app.services.user_data import COURSE_UNAVAILABLE

router = APIRouter(prefix="/api/realtime", tags=["realtime"])
logger = logging.getLogger(__name__)

MONTH_SPENT = {
    "code": "voice_minutes_exhausted",
    "message": "Seus minutos de aula com a Flua deste mês acabaram. Eles voltam no dia 1º.",
}


async def _guard_guided_lesson(lesson_id: str, user: AuthUser, *, claim: bool = True) -> int | None:
    """Guided voice lessons: subscribers, or one of a non-subscriber's trial lessons, within the
    lesson's time budget and, for subscribers, the month's minutes. Time is checked first so a spent
    lesson never takes a trial. With claim=False (a lesson already running) nothing is written: a
    non-subscriber passes only for a trial already taken for this lesson. Returns the lesson's seconds
    left (None: admins, no limit)."""
    if await conversation_credits.is_admin(user.id):
        return None
    time = await lesson_timer.get_status(user.id, lesson_id)
    if time["expiredReason"] == "month":
        raise HTTPException(status_code=403, detail=MONTH_SPENT)
    if time["expired"]:
        raise HTTPException(
            status_code=403,
            detail={"code": "lesson_time_expired", "message": "O tempo desta aula acabou."},
        )
    if claim:
        access = await guided_access.authorize(user.id, lesson_id, user.email)
    else:
        access = await guided_access.get_access(user.id, lesson_id, user.email)
    if access.can_start and (claim or access.reason != "trial_available"):
        return None if time["isUnlimited"] else int(time["remainingSeconds"])
    if access.reason == "trial_used":
        # Fewer than the limit used: this lesson's trial was taken on another account of the same e-mail.
        used_up = (access.trials_used or 0) >= guided_access.TRIAL_LIMIT
        raise HTTPException(
            status_code=403,
            detail={
                "code": "guided_trial_used",
                "message": "Aulas com a Flua são para assinantes. " + (
                    f"Suas {guided_access.TRIAL_LIMIT} aulas de teste já foram usadas." if used_up
                    else "Esta aula de teste já foi feita com este e-mail."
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
    "message": "Seus minutos grátis do Plantão acabaram.",
}

LESSON_FOR_SUBSCRIBERS = {
    "code": "lesson_for_subscribers",
    "message": "Esta aula com a Flua é para assinantes.",
}
LESSON_TIME_EXPIRED = {"code": "lesson_time_expired", "message": "O tempo desta aula acabou."}
LESSON_FREE_USED = {"code": "lesson_free_used", "message": "Esta aula grátis já foi feita com este e-mail."}
LESSON_UNAVAILABLE = {"code": "lesson_unavailable", "message": "Não conseguimos liberar a aula agora."}


async def _guard_site_lesson(body: RealtimeSessionRequest, user: AuthUser) -> bool:
    """The site's lesson (mode "lesson"): subscribers within the month's minutes, admins, and an account without a
    subscription only in one of the lessons the site gives for free (site_lessons), while that lesson's time is
    left (owner's decision D1, 11/12/2026), and only if the person did not take it on another account (E4; that
    claim fails closed). An unreadable plan passes ("unknown"), as everywhere a lesson is
    concerned (voice_minutes and lesson_timer fail open and log it). The OpenAI session itself is not cut by the
    server when the time ends: the site's timer and heartbeats end it. Returns whether the account is a free one,
    whose lesson always uses the mini model (review, 11/12/2026)."""
    month = await voice_minutes.get_status(user.id)
    if month["expired"]:
        raise HTTPException(status_code=403, detail=MONTH_SPENT)
    if month["planLevel"] != "free":
        return False
    if body.lessonId not in site_lessons.FREE_LESSON_IDS:
        raise HTTPException(status_code=403, detail=LESSON_FOR_SUBSCRIBERS)
    if (await lesson_timer.get_status(user.id, body.lessonId))["expired"]:
        raise HTTPException(status_code=403, detail=LESSON_TIME_EXPIRED)
    # The free lesson is the person's (E4): another account of the same e-mail does not get it again.
    try:
        granted = await site_lessons.claim(user.id, body.lessonId, user.email)
    except site_lessons.SiteLessonUnavailable as err:
        raise HTTPException(status_code=403, detail=LESSON_UNAVAILABLE) from err
    if not granted:
        raise HTTPException(status_code=403, detail=LESSON_FREE_USED)
    return True


async def _require_plan_language(user_id: str, language: str) -> None:
    try:
        await plan_language.require(user_id, language)
    except HTTPException as err:
        if err.status_code == 403:
            raise
        raise plantao.PlantaoUnavailable from err


async def _guard_plantao(body: RealtimeSessionRequest, user: AuthUser) -> plantao.Budget:
    """Plantão com a Flua: subscribers with minutes left this month, or an account with the free Plantão
    minutes (or a Retomada of a session that reserved them, within its time); then the topic's moderation.
    Access goes first, so a refused account costs no OpenAI call. An unreadable account or a moderation out
    of reach opens nothing (503 plantao_unavailable). A self-harm topic gets 422 topic_needs_care (care and the
    CVV); any other flagged topic 422 topic_refused. Every refusal here comes before the free reservation and the
    Plantão's trace row, so neither is written."""
    if body.plantao.targetLanguage == "es" and not get_settings().spanish_for(user.id):
        raise HTTPException(409, COURSE_UNAVAILABLE)
    try:
        if body.plantao.walletVersion:
            if body.pipelineMode:
                raise HTTPException(422, {"code": "invalid_request"})
            wallet = await plantao_wallet.balance(user)
            if wallet["unlimited"]:
                budget = plantao.Budget("admin", None)
            elif not wallet["availableSeconds"] and not wallet["activeSession"]:
                detail = plantao_wallet.MONTH_SPENT if wallet["monthlyLimit"] else plantao_wallet.SPENT
                raise HTTPException(403, detail, headers=plantao_wallet.PRIVATE)
            else:
                budget = plantao.Budget("wallet", None)
        else:
            budget = await plantao.open_budget(user.id, str(body.plantao.sessionId), user.email)
        if budget.refused == "month_spent":
            raise HTTPException(status_code=403, detail=MONTH_SPENT)
        if budget.refused == "free_spent":
            raise HTTPException(status_code=403, detail=PLANTAO_FREE_SPENT)
        form = body.plantao
        check_target = form.walletVersion or form.resume or form.openaiOnly or "targetLanguage" in form.model_fields_set
        if check_target or plan_language.enabled():
            opened_in = await plantao.opened_in(user.id, form)
            if opened_in is None:
                # A Plantão already open goes on in its language after a switch: its own clock ends it.
                await _require_plan_language(user.id, form.targetLanguage)
            elif opened_in != form.targetLanguage:
                raise HTTPException(422, {"code": "plantao_target_mismatch"})
        verdict = await plantao.moderate_topic(body.plantao.topic)
    except plantao.PlantaoUnavailable as err:
        raise HTTPException(status_code=503, detail=plantao.UNAVAILABLE) from err
    if verdict == "needs_care":
        raise HTTPException(status_code=422, detail=plantao.TOPIC_NEEDS_CARE)
    if verdict == "refused":
        raise HTTPException(status_code=422, detail=plantao.TOPIC_REFUSED)
    if budget.kind == "wallet":
        try:
            return await plantao_wallet.reserve(user, body.plantao)
        except plantao.PlantaoUnavailable as err:
            raise HTTPException(503, plantao.UNAVAILABLE, headers=plantao_wallet.PRIVATE) from err
    return budget


async def _reserve_plantao(body: RealtimeSessionRequest, user: AuthUser, budget: plantao.Budget) -> None:
    """A free session's first opening spends its free minutes now, after the provider answered: a provider
    failure costs none. Any other opening of it (a Retomada, or the reserve on OpenAI) takes one of the
    reservation's credentials. Minutes lost to another session meanwhile, or no credential left: 403, and the
    minted secret is never handed out."""
    if budget.kind != "free":
        return
    session_id = str(body.plantao.sessionId)
    try:
        held = budget if budget.resumed else await plantao.reserve_free(
            user.id, session_id, budget.seconds or 0, user.email,
        )
        granted = held is not None and (not held.resumed or await plantao.take_free_credential(user.id, session_id))
    except plantao.PlantaoUnavailable as err:
        raise HTTPException(status_code=503, detail=plantao.UNAVAILABLE) from err
    if not granted:
        raise HTTPException(status_code=403, detail=PLANTAO_FREE_SPENT)


async def create_session(
    body: RealtimeSessionRequest,
    response: Response,
    user: AuthUser = Depends(rate_limited("realtime", max_requests=20, window_seconds=60)),
) -> RealtimeSessionResponse:
    # Every supported provider can return an ephemeral credential.
    response.headers.update(plantao_wallet.PRIVATE)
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
    # The server's remaining time also bounds credential validity where the provider supports it.
    balance: int | None = None
    if body.mode in ("lesson", "guided_lesson"):
        await plan_language.require_for_lesson(user.id, body.language)
    if body.mode == "guided_lesson":
        balance = await _guard_guided_lesson(body.lessonId, user)
    free_lesson = await _guard_site_lesson(body, user) if body.mode == "lesson" else False
    budget = await _guard_plantao(body, user) if body.mode == "plantao" else None
    if budget:
        balance = budget.seconds
    connect_within = min(plantao.FREE_CONNECT_SECONDS, budget.seconds) if budget and budget.kind == "free" else None
    record_before_issue = body.mode == "plantao" and (body.plantao.targetLanguage != "en" or budget.kind == "wallet")
    try:
        relay = budget is not None and budget.kind == "wallet"
        result, fallback_reason = await _mint_voice(
            body, user, balance, free_lesson, relay=relay, connect_within=connect_within,
        )
        if relay:
            if not result.get("clientSecret") or not budget.attempt_id:
                raise HTTPException(502, plantao.UNAVAILABLE)
            result = plantao_ticket.protect(result, user.id, str(body.plantao.sessionId), budget.attempt_id)
        # Portuguese and Spanish reviews require a trace. Fail before issuing the reservation,
        # so the existing cancellation path can release it on a failed write.
        if record_before_issue and result.get("clientSecret"):
            await _record_session(user, body, result, fallback_reason)
    except Exception:
        if budget and budget.kind == "wallet":
            try:
                await plantao_wallet.complete_mint(user, body.plantao, budget, success=False)
            except plantao.PlantaoUnavailable:
                logger.warning("Wallet reservation will expire after a failed mint")
        raise
    if budget and budget.kind == "wallet":
        try:
            await plantao_wallet.complete_mint(user, body.plantao, budget, success=True)
        except plantao.PlantaoUnavailable as err:
            raise HTTPException(503, plantao.UNAVAILABLE, headers=plantao_wallet.PRIVATE) from err
    elif budget:
        await _reserve_plantao(body, user, budget)
    if body.mode == "plantao" and not record_before_issue and result.get("clientSecret"):
        await _record_session(user, body, result, fallback_reason)
    return RealtimeSessionResponse(success=True, **result)


router.add_api_route(
    "/session", create_session, methods=["POST"], response_model=RealtimeSessionResponse,
    route_class_override=PrivateVoiceRoute,
)


async def _record_session(user: AuthUser, body: RealtimeSessionRequest, result: dict, reason: str | None):
    try:
        await plantao.trace_session(
            user.id, body.plantao, result.get("provider", "openai"), result["model"], reason,
        )
    except plantao.PlantaoUnavailable as err:
        raise HTTPException(503, plantao.UNAVAILABLE, headers=plantao_wallet.PRIVATE) from err


async def _mint_voice(
    body: RealtimeSessionRequest, user: AuthUser, balance: int | None, free_lesson: bool, *, relay: bool,
    connect_within: int | None,
) -> tuple[dict, str | None]:
    # Access and time are checked above, before the provider: Gemini opens no gap in the plans.
    # Why a Plantão opens on OpenAI instead of Gemini (ADR 0005); None when it was no reserve.
    fallback_reason: str | None = None
    if body.mode == "plantao" and body.plantao.openaiOnly:
        # The app's own reserve: its Gemini session did not connect. Google is not asked again. It is a reserve only
        # when this account would be on Gemini; the app lists only "openai" here, so the choice is asked as if the
        # phone had listed Gemini too, as it did for the session that failed.
        if realtime.choose_provider(_with_gemini(body), user) == "gemini":
            fallback_reason = "client"
            _log_reserve(fallback_reason, None)
        result = await realtime.create_session(
            body, user=user, balance_seconds=balance, connect_within=connect_within,
        )
    elif realtime.choose_provider(body, user) == "gemini":
        try:
            result = await gemini_live.create_session(body, user, balance, relay=relay)
        except HTTPException as err:
            if body.mode != "plantao":  # the guided lesson has no reserve (ADR 0002)
                raise
            # ADR 0004: the Plantão opens on OpenAI. The switch happens here, at the opening, never mid-session.
            fallback_reason = getattr(err, "reason", "upstream")
            _log_reserve(fallback_reason, getattr(err, "google_status", None))
            result = await realtime.create_session(
                body, user=user, balance_seconds=balance, connect_within=connect_within,
            )
    else:
        result = await realtime.create_session(
            body, user=user, mini=free_lesson, balance_seconds=balance, connect_within=connect_within,
        )
    return result, fallback_reason


def _with_gemini(body: RealtimeSessionRequest) -> RealtimeSessionRequest:
    """The same request with Gemini among the phone's providers."""
    providers = list(body.voiceProviders)
    return body.model_copy(update={"voiceProviders": [*providers, "gemini"] if "gemini" not in providers else providers})


def _log_reserve(reason: str, google_status: int | None) -> None:
    """One line per Plantão that opens on the reserve: the owner greps `plantao_reserve_used` on Fly. The reason and
    Google's status only: never Google's error body, the topic or a secret."""
    logger.warning(
        "[Realtime] reserve provider=openai mode=plantao: plantao_reserve_used reason=%s google_status=%s",
        reason, google_status if google_status is not None else "-",
    )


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
