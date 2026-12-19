"""Wallet v1 contract with synthetic Supabase, voice and moderation transports."""
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
from cryptography.fernet import Fernet

from app.core import clock
from app.core.config import get_settings
from app.services import free_perks, plantao_media
from tests.test_plantao import SESSION_ID, USER_ID
from tests.test_plantao_gemini import _backend, _env, _start

BALANCE = {
    "freeSeconds": 300, "welcomeSeconds": 300, "monthlySeconds": 0, "monthlyLimit": 3600,
    "paidSeconds": 1200, "bonusSeconds": 24, "availableSeconds": 1524,
    "activeSession": False, "unlimited": False,
}
TIME = {"status": "time", "consumedSeconds": 15, "remainingSeconds": 585, "limitedBy": "session",
        "counted": True, "markDay": False}
FORM = {"walletVersion": 1}
HELD = {"sessionId": SESSION_ID, **FORM}
CONTEXT = "/api/plantao/context?walletVersion=1"


@pytest.fixture()
def wallet(monkeypatch):
    _env(monkeypatch, PLANTAO_MEDIA_KEY=Fernet.generate_key().decode(), PLANTAO_WALLET_LAUNCH_AT="2026-01-01T00:00:00Z", PLANTAO_WALLET_ENABLED="true",
         GEMINI_API_KEY="test", GEMINI_PLANTAO_ALL="true")


def setup(mock_transport, *, google_fails=False, both_fail=False, balance=None, refused=False, **actions):
    calls, attempts = [], []
    defaults = {"reserve": {"status": "reserved", "seconds": 600}, "issue": {"status": "issued"},
                "cancel": {"status": "cancelled"}, "beat": TIME, "finish": {**TIME, "remainingSeconds": 0}}
    google = (lambda _: httpx.Response(429)) if google_fails or both_fail else None
    fallback = _backend(calls, google=google, flagged=refused)

    def handler(request):
        path = request.url.path
        if both_fail and "client_secrets" in path:
            calls.append(("openai", None))
            return httpx.Response(400, json={"error": "private-provider-error"})
        if "/rpc/plantao_wallet_" not in path:
            return fallback(request)
        params = json.loads(request.content)
        assert params["p_user_id"] == USER_ID
        assert params["p_identity"] == free_perks.person_key("jhony@test.dev", USER_ID)
        assert params["p_email"] == "jhony@test.dev"
        action = params.get("p_action", "balance")
        calls.append((action, params))
        if action == "balance":
            return httpx.Response(200, json=balance if balance is not None else BALANCE)
        assert params["p_session_id"] == SESSION_ID
        if action == "reserve":
            attempts.append(params["p_attempt_id"])
        if action in ("issue", "cancel"):
            assert params["p_attempt_id"] == attempts[-1]
        result = actions.get(action, defaults[action])
        return httpx.Response(502, text="private-error") if result is None else httpx.Response(200, json=result)

    mock_transport(handler)
    return calls


def kinds(calls):
    return [kind for kind, _ in calls]


def test_off_by_default_no_implicit_switch_to_a_different_budget(client, auth_headers, mock_transport, monkeypatch):
    monkeypatch.delenv("PLANTAO_WALLET_ENABLED", raising=False)
    get_settings.cache_clear()
    calls = setup(mock_transport)
    assert client.get(CONTEXT, headers=auth_headers).status_code == 503
    assert _start(client, auth_headers, plantao=FORM).status_code == 503
    _env(monkeypatch, PLANTAO_WALLET_ENABLED="true", PLANTAO_WALLET_LAUNCH_AT="not-a-date")
    assert _start(client, auth_headers, plantao=FORM).status_code == 503
    assert not calls


def test_context_allows_extras_after_month_and_never_sends_internal_fields(wallet, client, auth_headers, mock_transport):
    setup(mock_transport, balance={**BALANCE, "private": "do-not-echo"})
    res = client.get(CONTEXT, headers=auth_headers)
    assert res.status_code == 200 and res.headers["cache-control"] == "private, no-store"
    assert res.json() == {"destination": "form", "freeSecondsRemaining": 1524, "monthSecondsRemaining": 0,
                          "lastLevel": None, "lastTopic": None, "lastTopics": [], "targetLanguage": "en"}
    setup(mock_transport, balance={**BALANCE, "availableSeconds": 0})
    assert client.get(CONTEXT, headers=auth_headers).status_code == 503


def test_legacy_client_never_spends_extras(wallet, client, auth_headers, mock_transport):
    calls = setup(mock_transport)
    assert _start(client, auth_headers).status_code == 200
    assert kinds(calls) == ["moderation", "google"]


@pytest.mark.parametrize(("left", "opening"), [(600, 30), (43, 30), (19, 19), (1, 1)])
def test_google_server_relay_allows_setup_before_the_exact_voice_budget(
    wallet, client, auth_headers, mock_transport, monkeypatch, left, opening,
):
    # Assert what is requested of Google. Closing an active socket still needs a live provider test.
    now = datetime(2026, 12, 18, 12, 0, 0, 950000, tzinfo=UTC)
    monkeypatch.setattr(clock, "now", lambda: now)
    calls = setup(mock_transport, reserve={"status": "reserved", "seconds": left})
    response = _start(client, auth_headers, plantao={**FORM, "resume": left != 600})
    assert response.status_code == 200 and response.json()["provider"] == "gemini"
    request = json.loads(dict(calls)["google"].content)
    assert request["uses"] == 1
    assert datetime.fromisoformat(request["newSessionExpireTime"]) == now + timedelta(seconds=opening)
    assert datetime.fromisoformat(request["expireTime"]) == now + timedelta(seconds=left + opening)
    assert response.json()["mediaRelay"] is True
    assert response.json()["clientSecret"].startswith("pm1.")


@pytest.mark.parametrize(("left", "opening"), [(600, 30), (43, 30), (19, 19), (1, 10)])
@pytest.mark.parametrize("route", ["direct", "upstream-fallback", "client-fallback"])
def test_openai_new_call_window_is_short_on_every_wallet_path(
    wallet, client, auth_headers, mock_transport, left, opening, route,
):
    calls = setup(mock_transport, google_fails=True, reserve={"status": "reserved", "seconds": left})
    providers = ("openai", "gemini") if route == "upstream-fallback" else ("openai",)
    form = {**FORM, "openaiOnly": route == "client-fallback"}
    response = _start(client, auth_headers, providers=providers, plantao=form)
    assert response.status_code == 200 and response.json()["provider"] == "openai"
    assert ("google" in dict(calls)) == (route == "upstream-fallback")
    assert dict(calls)["openai"]["expires_after"] == {"anchor": "created_at", "seconds": opening}


def test_openai_credentials_unchanged_without_wallet_hold(wallet, client, auth_headers, mock_transport):
    calls = setup(mock_transport)
    assert _start(client, auth_headers, providers=("openai",)).status_code == 200
    assert "expires_after" not in dict(calls)["openai"]
    calls = setup(mock_transport, balance={**BALANCE, "unlimited": True})
    assert _start(client, auth_headers, providers=("openai",), plantao=FORM).status_code == 200
    assert "reserve" not in dict(calls)
    assert "expires_after" not in dict(calls)["openai"]


def test_wallet_moderation_and_pipeline_precede_reservation(wallet, client, auth_headers, mock_transport):
    calls = setup(mock_transport, refused=True)
    assert _start(client, auth_headers, plantao=FORM, pipelineMode=True).status_code == 422
    assert _start(client, auth_headers, plantao=FORM).status_code == 422
    assert kinds(calls) == ["balance", "moderation"]


@pytest.mark.parametrize("result,code", [
    ({"status": "spent"}, 403), ({"status": "month_spent"}, 403), ({"status": "busy"}, 409),
    ({"status": "closed"}, 409), ({"status": "reserved", "seconds": 601}, 503), (None, 503),
])
def test_no_mint_without_confirmed_hold(wallet, client, auth_headers, mock_transport, result, code):
    calls = setup(mock_transport, reserve=result)
    res = _start(client, auth_headers, plantao=FORM)
    assert res.status_code == code and "private-error" not in res.text
    assert kinds(calls) == ["balance", "moderation", "reserve"]


def test_fallback_uses_one_hold_and_reconnect_reuses_session(wallet, client, auth_headers, mock_transport):
    calls = setup(mock_transport, google_fails=True)
    res = _start(client, auth_headers, plantao=FORM)
    assert res.status_code == 200 and res.headers["cache-control"] == "private, no-store"
    assert kinds(calls) == ["balance", "moderation", "reserve", "google", "openai", "issue"]
    assert calls[2][1]["p_resume"] is False
    calls.clear()
    assert _start(client, auth_headers, plantao={**FORM, "openaiOnly": True}).status_code == 200
    assert kinds(calls) == ["balance", "moderation", "reserve", "openai", "issue"]
    assert calls[2][1]["p_resume"] is True


def test_no_secret_on_failure_and_provider_failure_releases_hold(wallet, client, auth_headers, mock_transport, caplog):
    calls = setup(mock_transport, both_fail=True)
    assert _start(client, auth_headers, plantao=FORM).status_code == 502
    assert "private-provider-error" not in caplog.text
    assert kinds(calls) == ["balance", "moderation", "reserve", "google", "openai", "cancel"]
    setup(mock_transport, issue=None)
    res = _start(client, auth_headers, plantao=FORM)
    assert res.status_code == 503 and "auth_tokens" not in res.text and "private-error" not in res.text


def test_authenticated_ready_beat_and_finish(wallet, client, auth_headers, mock_transport, monkeypatch):
    close = AsyncMock()
    monkeypatch.setattr(plantao_media, "close_session", close)
    calls = setup(mock_transport)
    assert client.post("/api/plantao/finish", json=HELD).status_code == 401
    assert client.post("/api/plantao/finish", headers=auth_headers, json={"sessionId": SESSION_ID}).status_code == 422
    res = client.post("/api/plantao/heartbeat", headers=auth_headers,
                      json={**HELD, "connected": True, "heartbeatId": "ready", "deltaSeconds": 0})
    assert res.status_code == 200 and res.json()["remainingSeconds"] == 585
    assert calls[0][1]["p_connected"] is True and calls[0][1]["p_heartbeat_id"] == "ready"
    res = client.post("/api/plantao/finish", headers=auth_headers, json=HELD)
    assert res.status_code == 200 and res.headers["cache-control"] == "private, no-store"
    assert res.json()["expired"] and res.json()["remainingSeconds"] == 0
    assert kinds(calls) == ["beat", "finish"]
    close.assert_awaited_once_with(USER_ID, SESSION_ID)
    setup(mock_transport, finish={"status": "missing"})
    assert client.post("/api/plantao/finish", headers=auth_headers, json=HELD).status_code == 409
