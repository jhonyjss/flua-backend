"""User-data reads/writes against Supabase (parity with the Nuxt composables).

Ported queries:
- profiles row             ← useAuth.fetchProfile (camelCase mapping)
- dashboard stats          ← useLessonProgress.getDashboardStats
- completed lesson ids     ← useLessonProgress.getCompletedLessonIds
- recent sessions          ← useLessonProgress.getRecentSessions
- streak                   ← useStreaks.getStreak (user_streaks)
- subscription             ← useSubscription (stripe_subscriptions)

All queries are filtered by the *authenticated* user id (service-role key
bypasses RLS, so the filter is the security boundary).
"""
from fastapi import HTTPException

from app.core.config import get_settings
from app.schemas.users import (
    DashboardStats,
    PlanLanguage,
    RecentSession,
    SkillAverages,
    SkillWeeklyPoint,
    Streak,
    SubscriptionInfo,
    UpdateProfileRequest,
    UserProfile,
)
from app.services import plan_language, revenuecat
from app.services import supabase_admin as db


def map_profile(row: dict) -> UserProfile:
    return UserProfile(
        id=row.get("id", ""),
        fullName=row.get("full_name"),
        avatarUrl=row.get("avatar_url"),
        createdAt=row.get("created_at"),
        xp=row.get("xp") or 0,
        level=row.get("level") or 1,
        englishLevel=row.get("english_level"),
        placementLevel=row.get("placement_level"),
        explanationLanguage=row.get("explanation_language") or "pt",
        targetLanguage=row.get("target_language") or "en",
        learningGoals=row.get("learning_goals") or [],
        dailyGoalXp=row.get("daily_goal_xp") or 20,
        motivation=row.get("motivation") or "daily",
    )


async def get_profile(user_id: str) -> UserProfile | None:
    row = await db.select_one("profiles", {"id": user_id})
    return map_profile(row) if row else None


def build_profile_update(body: UpdateProfileRequest) -> dict:
    """camelCase request → snake_case column updates (only provided fields)."""
    values: dict = {}
    if body.fullName is not None:
        values["full_name"] = body.fullName.strip() or None
    if body.explanationLanguage is not None:
        values["explanation_language"] = body.explanationLanguage
    if body.targetLanguage is not None:
        values["target_language"] = body.targetLanguage
    if body.learningGoals is not None:
        values["learning_goals"] = body.learningGoals
    if body.dailyGoalXp is not None:
        values["daily_goal_xp"] = body.dailyGoalXp
    if body.motivation is not None:
        values["motivation"] = body.motivation
    return values


# Spanish is off for this account (SPANISH_ENABLED, SPANISH_USER_IDS): neither the course nor its Plantão opens.
COURSE_UNAVAILABLE = {"code": "course_unavailable", "message": "O curso de espanhol ainda não está disponível."}


def _unavailable(course: str | None, user_id: str) -> bool:
    return course == "es" and not get_settings().spanish_for(user_id)


async def _changes_course(user_id: str, course: str) -> bool:
    saved = await get_profile(user_id)
    return saved is None or saved.targetLanguage != course


async def update_profile(user_id: str, body: UpdateProfileRequest) -> UserProfile | None:
    course = body.targetLanguage
    # Only a change of course is refused: the site sends the course with every save of the profile.
    if course and (_unavailable(course, user_id) or plan_language.enabled()) and await _changes_course(user_id, course):
        if _unavailable(course, user_id):
            raise HTTPException(409, COURSE_UNAVAILABLE)
        await plan_language.require(user_id, course, status=409)
    values = build_profile_update(body)
    if values:
        try:
            await db.update("profiles", {"id": user_id}, values)
        except HTTPException as err:
            raise await plan_language.refused_by_database(user_id, course, err) if course else err
    return await get_profile(user_id)


async def switch_language(user_id: str, language: str) -> PlanLanguage | None:
    """The change of course that a subscriber confirmed: it spends the switch of the next 12 months. An account with no
    live plan, or a server with the lock off, changes as in the profile."""
    if plan_language.enabled():
        if _unavailable(language, user_id) and await _changes_course(user_id, language):
            raise HTTPException(409, COURSE_UNAVAILABLE)
        return await plan_language.switch(user_id, language)
    # Portuguese is taught in English; the other two, in Portuguese.
    body = UpdateProfileRequest(targetLanguage=language, explanationLanguage="en" if language == "pt" else "pt")
    profile = await update_profile(user_id, body)
    return PlanLanguage(language=profile.targetLanguage) if profile else None


def compute_dashboard_stats(
    profile_row: dict | None,
    progress_rows: list[dict],
    session_rows: list[dict],
) -> DashboardStats:
    """Pure aggregation — mirrors getDashboardStats in the Nuxt composable."""
    completed = [p for p in progress_rows if p.get("status") == "completed"]
    in_progress = [p for p in progress_rows if p.get("status") == "in_progress"]
    total_seconds = sum(s.get("elapsed_seconds") or 0 for s in session_rows)
    goals = sum(s.get("goals_completed") or 0 for s in session_rows)
    ratings = [s["rating"] for s in session_rows if s.get("rating")]
    return DashboardStats(
        xp=(profile_row or {}).get("xp") or 0,
        level=(profile_row or {}).get("level") or 1,
        englishLevel=(profile_row or {}).get("english_level"),
        lessonsCompleted=len(completed),
        lessonsInProgress=len(in_progress),
        totalTimeMinutes=total_seconds // 60,
        totalSessions=len(session_rows),
        totalGoalsCompleted=goals,
        averageRating=round(sum(ratings) / len(ratings), 2) if ratings else 0,
        recentSessions=[
            RecentSession(
                id=str(s.get("id", "")),
                lesson_id=s.get("lesson_id"),
                started_at=s.get("started_at"),
                rating=s.get("rating"),
                elapsed_seconds=s.get("elapsed_seconds") or 0,
                status=s.get("status"),
            )
            for s in session_rows[:5]
        ],
    )


async def get_dashboard_stats(user_id: str) -> DashboardStats:
    profile_row = await db.select_one("profiles", {"id": user_id})
    progress_rows = await db.select_many("lesson_progress", {"user_id": user_id})
    session_rows = await db.select_many(
        "class_sessions", {"user_id": user_id}, order="started_at.desc",
    )
    return compute_dashboard_stats(profile_row, progress_rows, session_rows)


async def get_completed_lesson_ids(user_id: str) -> list[str]:
    rows = await db.select_many(
        "lesson_progress",
        {"user_id": user_id, "status": "completed"},
        select="lesson_id",
    )
    return [r["lesson_id"] for r in rows if r.get("lesson_id")]


async def get_recent_sessions(user_id: str, limit: int = 10) -> list[RecentSession]:
    rows = await db.select_many(
        "class_sessions", {"user_id": user_id}, order="started_at.desc", limit=limit,
    )
    return [
        RecentSession(
            id=str(r.get("id", "")),
            lesson_id=r.get("lesson_id"),
            started_at=r.get("started_at"),
            rating=r.get("rating"),
            elapsed_seconds=r.get("elapsed_seconds") or 0,
            status=r.get("status"),
        )
        for r in rows
    ]


async def get_streak(user_id: str) -> Streak:
    row = await db.select_one("user_streaks", {"user_id": user_id})
    if not row:
        return Streak()
    return Streak(
        current_streak=row.get("current_streak") or 0,
        longest_streak=row.get("longest_streak") or 0,
        total_practice_days=row.get("total_practice_days") or 0,
        last_practice_date=row.get("last_practice_date"),
        weekly_activity=row.get("weekly_activity") or [],
    )


ACTIVE_STATUSES = {"active", "trialing", "past_due"}


def map_subscription(row: dict | None) -> SubscriptionInfo:
    if not row:
        return SubscriptionInfo()
    status = row.get("status")
    return SubscriptionInfo(
        isSubscribed=status in ACTIVE_STATUSES,
        # The table stores the tier in `plan_name` (e.g. "starter_monthly").
        # There are no `plan_level`/`plan` columns, so without this fallback
        # planLevel was always None → every paid user was treated as "free".
        planLevel=row.get("plan_level") or row.get("plan") or row.get("plan_name"),
        planName=row.get("plan_name"),
        status=status,
        cancelAtPeriodEnd=bool(row.get("cancel_at_period_end")),
        currentPeriodEnd=row.get("current_period_end"),
    )


async def get_subscription(user_id: str, *, require_status: bool = False) -> SubscriptionInfo:
    # A user can have multiple rows (an old/canceled sub + the current one).
    # select_one returns an arbitrary row — which could be the canceled one,
    # wrongly marking a paying user as unsubscribed. Pick the active sub (else
    # the most recently updated row).
    rows = await db.select_many(
        "stripe_subscriptions", {"user_id": user_id}, order="updated_at.desc", limit=20
    )
    stripe = SubscriptionInfo()
    if rows:
        chosen = next((r for r in rows if r.get("status") in ACTIVE_STATUSES), rows[0])
        stripe = map_subscription(chosen).model_copy(update={"source": "stripe"})
    # A plan bought in the app (App Store / Google Play, through RevenueCat) counts too; with both
    # active, the higher plan wins.
    store = await revenuecat.stored(user_id, require_status=require_status and not stripe.isSubscribed)
    if store.isSubscribed and (not stripe.isSubscribed or _rank(store) > _rank(stripe)):
        return store
    return stripe


def _rank(info: SubscriptionInfo) -> int:
    level = (info.planLevel or "").lower()
    return next((rank for name, rank in revenuecat.PLAN_RANK.items() if level.startswith(name)), 1)


def _int(value: object) -> int:
    return int(value) if isinstance(value, (int, float)) else 0


async def get_skill_averages(user_id: str, language: str = "en") -> SkillAverages:
    """Confidence-weighted per-skill averages (user_skill_averages view)."""
    row = await db.select_one(
        "user_skill_averages", {"user_id": user_id, "language": language}
    )
    if not row:
        return SkillAverages()
    return SkillAverages(
        grammar=_int(row.get("grammar")),
        vocabulary=_int(row.get("vocabulary")),
        pronunciation=_int(row.get("pronunciation")),
        conversation=_int(row.get("conversation")),
        comprehension=_int(row.get("comprehension")),
        evaluationsCount=_int(row.get("evaluations_count")),
    )


async def get_skill_weekly(user_id: str, language: str = "en") -> list[SkillWeeklyPoint]:
    """Weekly per-skill series for the evolution chart (user_skill_weekly view)."""
    rows = await db.select_many(
        "user_skill_weekly",
        {"user_id": user_id, "language": language},
        order="week.asc",
    )
    return [
        SkillWeeklyPoint(
            week=str(r.get("week", "")),
            grammar=_int(r.get("grammar")),
            vocabulary=_int(r.get("vocabulary")),
            pronunciation=_int(r.get("pronunciation")),
            conversation=_int(r.get("conversation")),
        )
        for r in rows
    ]
