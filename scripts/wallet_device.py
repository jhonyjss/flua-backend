"""Run only as python -m scripts.wallet_device. Disposable learner, no real login or external webhook."""

import argparse
import os
import secrets
import socket
import time
from contextlib import suppress
from datetime import date
from typing import Annotated
from unittest.mock import patch
from uuid import uuid4

import jwt
import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.core.auth import AuthUser, get_current_user
from app.routers import revenuecat, users
from app.schemas.users import SubscriptionInfo
from app.services import user_data
from scripts.wallet_sandbox import sandbox
from scripts.wallet_test_store import check_key, refresh_test_store

EMAIL = "learner@example.test"
LOCAL = "127.0.0.1"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--test-store", action="store_true")
    args = parser.parse_args()
    key = os.getenv("FLUA_TEST_STORE_KEY", "") if args.test_store else ""
    if args.test_store:
        check_key(key)
    with sandbox() as (conn, cfg), socket.socket() as auth, socket.socket() as api:
        auth.bind((LOCAL, 54441))
        api.bind((LOCAL, 54442))
        owner = str(uuid4())
        conn.execute("INSERT INTO auth.users(id,email) VALUES (%s,%s)", (owner, EMAIL))
        conn.execute("INSERT INTO public.profiles(id) VALUES (%s)", (owner,))
        profile = {"id": owner, "full_name": "Alex"}
        refresh = secrets.token_urlsafe(32)
        app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=[LOCAL])

        @app.middleware("http")
        async def guard(request: Request, call_next):
            is_auth = request.url.path == "/auth/v1/token"
            port = request.scope["server"][1]
            if request.headers.get("origin") or port != (54441 if is_auth else 54442):
                return JSONResponse({}, status_code=403)
            response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
            return response

        @app.post("/auth/v1/token")
        async def login(request: Request, grant_type: str):
            body = await request.json()
            if not isinstance(body, dict):
                raise HTTPException(400, "Expected a JSON object")
            if grant_type == "password":
                valid = body.get("email") == EMAIL and body.get("password") == "FluaLocal5"
            else:
                valid = grant_type == "refresh_token" and body.get("refresh_token") == refresh
            if not valid:
                raise HTTPException(400, "Use only the disposable learner")
            now = int(time.time())
            claims = {"sub": owner, "email": EMAIL, "aud": "authenticated", "iat": now, "exp": now + 3600}
            return {
                "user": {"id": owner, "email": EMAIL, "email_confirmed_at": "2026-01-01T00:00:00Z",
                         "app_metadata": {"provider": "email"}, "user_metadata": {}},
                "access_token": jwt.encode(claims, cfg.supabase_jwt_secret, algorithm="HS256"),
                "refresh_token": refresh, "token_type": "bearer", "expires_in": 3600,
            }

        async def read(table, filters):
            assert table == "profiles" and filters == {"id": owner}
            return profile

        async def write(table, filters, values):
            assert table == "profiles" and filters == {"id": owner}
            profile.update(values)

        # Allow only the actual profile and wallet handlers. No sync, store, AI or admin routes.
        app.get("/api/users/me/profile")(users.get_profile)
        app.patch("/api/users/me/profile")(users.update_profile)

        @app.get("/api/revenuecat/wallet")
        async def wallet(user: Annotated[AuthUser, Depends(get_current_user)]):
            if user.id != owner:
                raise HTTPException(403, "Wrong learner")
            if key:
                await refresh_test_store(cfg, owner, key)
            return await revenuecat.wallet(user)

        @app.get("/api/users/me/summary")
        async def summary(user: Annotated[AuthUser, Depends(get_current_user)]):
            return {"profile": await user_data.get_profile(user.id), "xp": {"total": 0, "today": 0},
                    "streak": {"current": 0, "longest": 0, "lastPracticeDay": None}, "achievements": [],
                    "reviewsDue": 0, "serverDay": date.today().isoformat(),
                    "tracks": {"fundamentals": {"completedActivityIds": [], "currentActivityId": None}}}

        @app.get("/api/users/me/subscription")
        async def subscription(user: Annotated[AuthUser, Depends(get_current_user)]):
            return SubscriptionInfo()

        @app.get("/api/plantao/context")
        async def context(user: Annotated[AuthUser, Depends(get_current_user)], targetLanguage: str = "en"):
            balance = await revenuecat.wallet(user)
            return {"destination": "form", "targetLanguage": targetLanguage, "lastTopic": None, "lastTopics": [],
                    "lastLevel": None, "freeSecondsRemaining": balance["freeSeconds"], "monthSecondsRemaining": None}

        @app.get("/api/plantao/history")
        async def history(user: Annotated[AuthUser, Depends(get_current_user)]):
            return {"items": []}

        with patch.multiple(user_data.db, select_one=read, update=write):
            config = uvicorn.Config(app, access_log=False, proxy_headers=False, log_level="warning")
            print("Local learner ready on loopback. Stop with Ctrl+C.", flush=True)
            uvicorn.Server(config).run(sockets=[auth, api])


if __name__ == "__main__":
    with suppress(KeyboardInterrupt):
        main()
