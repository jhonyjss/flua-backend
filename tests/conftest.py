import time

import jwt
import pytest
from fastapi.testclient import TestClient

import app.core.http as http_mod
from app.core.config import get_settings
from app.core.rate_limit import reset_rate_limits
from app.services import account_block

JWT_SECRET = "test-jwt-secret"


@pytest.fixture(autouse=True)
def settings_env(monkeypatch):
    """Deterministic settings for every test."""
    env = {
        "APP_ENV": "test",
        "SUPABASE_URL": "https://test.supabase.co",
        "SUPABASE_JWT_SECRET": JWT_SECRET,
        "SUPABASE_SERVICE_KEY": "service-key",
        "ANTHROPIC_API_KEY": "sk-ant-test",
        "OPENAI_API_KEY": "sk-openai-test",
        "GOOGLE_TTS_API_KEY": "g-test",
        "ELEVENLABS_API_KEY": "el-test",
        "DEEPGRAM_API_KEY": "dg-test",
        "STRIPE_SECRET_KEY": "sk_test_123",
        "STRIPE_WEBHOOK_SECRET": "whsec_test",
        "STRIPE_PRICE_STARTER_MONTHLY": "price_starter_m",
        "STRIPE_PRICE_STARTER_YEARLY": "price_starter_y",
        "STRIPE_PRICE_PRO_MONTHLY": "price_pro_m",
        "STRIPE_PRICE_PRO_YEARLY": "price_pro_y",
        "OPENAI_REALTIME_VAD_EAGERNESS": "low",
        "OPENAI_REALTIME_LESSON_VAD_EAGERNESS": "medium",
        "OPENAI_REALTIME_GUIDED_VOICE_SPEED": "1.1",
        # The free perks' person key (flueai-app spec 2026-12-11-seguranca-voz-e-contas, A3).
        "PERK_IDENTITY_SECRET": "perk-test-secret",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    reset_rate_limits()
    account_block.reset()
    yield
    get_settings.cache_clear()


@pytest.fixture()
def client() -> TestClient:
    from app.main import create_app

    return TestClient(create_app())


def make_token(user_id: str = "00000000-0000-0000-0000-000000000001", email: str = "jhony@test.dev") -> str:
    return jwt.encode(
        {"sub": user_id, "email": email, "aud": "authenticated", "exp": int(time.time()) + 3600},
        JWT_SECRET,
        algorithm="HS256",
    )


@pytest.fixture()
def auth_headers() -> dict:
    return {"Authorization": f"Bearer {make_token()}"}


@pytest.fixture()
def mock_transport(monkeypatch):
    """Install an httpx.MockTransport for all outbound provider calls.

    Usage: mock_transport(handler) where handler(request) -> httpx.Response.

    Every signed-in request also reads whether the account is blocked. That read is answered here (not
    blocked) and never reaches the handler, so a test sees only the calls of its own route.
    `block_reads=True` hands it to the handler too (tests/test_account_block.py).
    """
    import httpx

    def installer(handler, *, block_reads=False):
        def answer(request: httpx.Request) -> httpx.Response:
            is_block_read = request.url.params.get("select") == "is_blocked,is_active"
            if is_block_read and not block_reads:
                return httpx.Response(200, json=[{"is_blocked": False, "is_active": True}])
            return handler(request)

        transport = httpx.MockTransport(answer)
        monkeypatch.setattr(http_mod, "transport_factory", lambda: transport)
        return transport

    return installer
