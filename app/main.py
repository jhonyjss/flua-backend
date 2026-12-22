"""FlueAI backend — FastAPI application factory."""
import asyncio
import logging
import uuid

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.core.config import get_settings
from app.core.telegram import notify_telegram
from app.routers import (
    admin_accounts,
    ai,
    app_progress,
    avatar,
    battle_invite,
    battles,
    billing,
    classroom,
    events,
    first_conversation,
    first_greeting,
    health,
    learning,
    learning_intel,
    plantao,
    plantao_audio,
    realtime,
    reports,
    revenuecat,
    stories,
    study,
    users,
    voice,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")


# httpx includes remote resource IDs (including private call URLs) in INFO logs.
logging.getLogger("httpx").setLevel(logging.WARNING)


def _validate_production(settings) -> None:
    """Fail fast (at boot) rather than silently running insecurely in prod."""
    if settings.app_env != "production":
        return
    missing = [
        name
        for name in ("supabase_url", "supabase_service_key")
        if not getattr(settings, name)
    ]
    # Auth needs HS256 secret OR the JWKS endpoint (derived from supabase_url).
    if not settings.supabase_jwt_secret and not settings.supabase_url:
        missing.append("supabase_jwt_secret_or_supabase_url")
    if missing:
        raise RuntimeError(f"Missing required production settings: {sorted(set(missing))}")
    origins = settings.cors_origin_list
    if not origins or "*" in origins:
        raise RuntimeError("CORS_ORIGINS must be an explicit allowlist in production (never '*').")


def create_app() -> FastAPI:
    settings = get_settings()
    _validate_production(settings)
    app = FastAPI(
        title="FlueAI Backend",
        version="0.1.0",
        docs_url="/docs" if settings.app_env != "production" else None,
        redoc_url="/redoc" if settings.app_env != "production" else None,
        openapi_url="/openapi.json" if settings.app_env != "production" else None,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        # Narrowed from "*": only the verbs/headers the frontend actually uses.
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    @app.middleware("http")
    async def _security_headers(request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.exception_handler(Exception)
    async def _unhandled_exception(request: Request, exc: Exception) -> JSONResponse:
        """Alert on any unhandled 500 and return a generic, ref'd response.

        HTTPException / validation errors have their own handlers and are not
        caught here — only genuine unhandled bugs, which are what we want paged.
        """
        ref = uuid.uuid4().hex[:8]
        logging.getLogger("flueai.errors").exception(
            "[unhandled] ref=%s %s %s", ref, request.method, request.url.path
        )
        await notify_telegram(
            f"🐞 Backend 500 (ref: {ref})\n{request.method} {request.url.path}\n"
            f"{type(exc).__name__}: {str(exc)[:300]}",
            signature=f"be:{type(exc).__name__}:{request.url.path}",
        )
        return JSONResponse(
            status_code=500,
            content={"success": False, "error": f"Ocorreu um erro inesperado. (ref: {ref})"},
        )

    @app.on_event("startup")
    def _warm_speech_pipeline() -> None:
        try:
            from app.services.speech_correction import warm_speech_pipeline

            warm_speech_pipeline()
        except Exception as exc:
            logging.getLogger("flueai.startup").warning(
                "Speech pipeline warm-up skipped: %s", exc
            )

    @app.on_event("startup")
    async def _recover_media() -> None:
        from app.services import plantao_media

        if settings.plantao_media_key:
            app.state.media_recovery = asyncio.create_task(plantao_media.recover())

    @app.on_event("shutdown")
    async def _close_http_clients() -> None:
        from app.core.http import close_http_clients
        from app.services import plantao_media
        from app.services.classroom.realtime_connection import shutdown

        recovery = getattr(app.state, "media_recovery", None)
        if recovery is not None:
            recovery.cancel()
            await asyncio.gather(recovery, return_exceptions=True)
        await plantao_media.shutdown()
        await shutdown()
        await close_http_clients()

    app.include_router(health.router)
    app.include_router(admin_accounts.router)
    app.include_router(ai.router)
    app.include_router(avatar.router)
    app.include_router(battle_invite.router)
    app.include_router(battles.router)
    app.include_router(voice.router)
    app.include_router(realtime.router)
    app.include_router(classroom.router)
    app.include_router(billing.router)
    app.include_router(events.router)
    app.include_router(first_conversation.router)
    app.include_router(first_greeting.router)
    app.include_router(revenuecat.router)
    app.include_router(users.router)
    app.include_router(learning.router)
    app.include_router(app_progress.router)
    app.include_router(learning_intel.router)
    app.include_router(plantao.router)
    app.include_router(plantao_audio.router)
    app.include_router(reports.router)
    app.include_router(study.user_router)
    app.include_router(study.content_router)
    app.include_router(stories.router)
    return app


app = create_app()
