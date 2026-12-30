"""User-data endpoints consumed by the Nuxt service layer (TanStack Query)."""
import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.core.auth import AuthUser, get_account, get_current_user
from app.core.rate_limit import rate_limited
from app.schemas.users import (
    AccountSubscription,
    CompletedLessons,
    MistakeIn,
    PlanLanguage,
    DashboardStats,
    RecentSession,
    SkillAverages,
    SkillWeeklyPoint,
    Streak,
    SwitchLanguageRequest,
    UpdateProfileRequest,
    UserProfile,
)
from app.services import account, learner_memory, plan_language, user_data

router = APIRouter(prefix="/api/users/me", tags=["users"])


@router.get("/profile", response_model=UserProfile)
async def get_profile(user: AuthUser = Depends(get_current_user)) -> UserProfile:
    profile = await user_data.get_profile(user.id)
    if not profile:
        raise HTTPException(404, "Perfil não encontrado")
    return profile


@router.patch("/profile", response_model=UserProfile)
async def update_profile(
    body: UpdateProfileRequest, user: AuthUser = Depends(get_current_user),
) -> UserProfile:
    profile = await user_data.update_profile(user.id, body)
    if not profile:
        raise HTTPException(404, "Perfil não encontrado")
    return profile


@router.post("/mistakes", status_code=204)
async def record_mistake(
    body: MistakeIn,
    user: AuthUser = Depends(rate_limited("mistakes", max_requests=30, window_seconds=60)),
) -> Response:
    """A correction Flua made; she brings recent ones back in later classes. Never fails loudly."""
    await learner_memory.record(user.id, body)
    return Response(status_code=204)


@router.get("/dashboard-stats", response_model=DashboardStats)
async def dashboard_stats(user: AuthUser = Depends(get_current_user)) -> DashboardStats:
    return await user_data.get_dashboard_stats(user.id)


@router.get("/streak", response_model=Streak)
async def streak(user: AuthUser = Depends(get_current_user)) -> Streak:
    return await user_data.get_streak(user.id)


@router.get("/skill-averages", response_model=SkillAverages)
async def skill_averages(
    language: str = Query("en"), user: AuthUser = Depends(get_current_user),
) -> SkillAverages:
    return await user_data.get_skill_averages(user.id, language)


@router.get("/skill-weekly", response_model=list[SkillWeeklyPoint])
async def skill_weekly(
    language: str = Query("en"), user: AuthUser = Depends(get_current_user),
) -> list[SkillWeeklyPoint]:
    return await user_data.get_skill_weekly(user.id, language)


@router.get("/completed-lessons", response_model=CompletedLessons)
async def completed_lessons(user: AuthUser = Depends(get_current_user)) -> CompletedLessons:
    return CompletedLessons(lessonIds=await user_data.get_completed_lesson_ids(user.id))


@router.get("/sessions", response_model=list[RecentSession])
async def sessions(
    limit: int = Query(default=10, ge=1, le=50),
    user: AuthUser = Depends(get_current_user),
) -> list[RecentSession]:
    return await user_data.get_recent_sessions(user.id, limit)


@router.get("/subscription", response_model=AccountSubscription)
async def subscription(response: Response, user: AuthUser = Depends(get_account)) -> AccountSubscription:
    response.headers["Cache-Control"] = "private, no-store"
    try:
        subscription = await user_data.get_subscription(user.id, require_status=True)
        plan = await plan_language.read(user.id)
        return AccountSubscription(**subscription.model_dump(), **plan.model_dump())
    except (HTTPException, httpx.HTTPError, ValueError):
        # A failed lookup cannot safely invite the customer to pay again.
        raise HTTPException(503, "Subscription state unavailable",
                            headers={"Cache-Control": "private, no-store"}) from None


@router.post("/subscription/language", response_model=PlanLanguage)
async def switch_language(
    body: SwitchLanguageRequest, response: Response,
    user: AuthUser = Depends(rate_limited("plan_language", max_requests=10, window_seconds=60)),
) -> PlanLanguage:
    """The subscriber's own switch, once every 12 months. Sending the same one again counts nothing."""
    response.headers["Cache-Control"] = "private, no-store"
    done = await user_data.switch_language(user.id, body.language)
    if not done:
        raise HTTPException(404, "Perfil não encontrado")
    return done


@router.delete("", status_code=204)
async def delete_me(
    user: AuthUser = Depends(rate_limited("delete_account", max_requests=3, window_seconds=3600, allow_blocked=True)),
) -> None:
    """Deletes the whole Flue.AI account (app and web): subscription, files, progress, login."""
    await account.delete_account(user.id)
