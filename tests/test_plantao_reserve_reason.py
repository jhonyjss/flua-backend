"""Why a Plantão went to the reserve on OpenAI (flueai-app docs/specs/2026-12-12-plantao-reserva-e-denuncia.md,
ticket 02; ADR 0005): the reason goes in plantao_sessions.fallback_reason (flueai migration
20261212_plantao_fallback_and_reports.sql) and in the log line `plantao_reserve_used reason=<reason>`.
Seam: POST /api/realtime/session, mode "plantao". Supabase, OpenAI and Google are faked at the HTTP boundary."""
import httpx
import pytest

from app.core.config import get_settings
from tests.test_plantao import USER_ID
from tests.test_plantao_gemini import (
    GEMINI_KEY,
    _answers,
    _google_answering_after,
    _kinds,
    _raises,
)
from tests.test_plantao_gemini import _backend as _gemini_backend
from tests.test_plantao_tracking import _row, _start, _with_table

# Google's error bodies carry its own wording; none of it may reach the log.
GOOGLE_WORDS = "Quota exceeded for project 1234 on gemini-live"



@pytest.fixture()
def gemini_on(monkeypatch):
    """Gemini for the test account (the list), with a key."""
    monkeypatch.setenv("GEMINI_API_KEY", GEMINI_KEY)
    monkeypatch.setenv("GEMINI_LIVE_USER_IDS", USER_ID)
    monkeypatch.delenv("GEMINI_PLANTAO_ALL", raising=False)
    get_settings.cache_clear()


GOOGLE_FAILURES = {
    "quota-429": (_answers(429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": GOOGLE_WORDS}}),
                  "quota"),
    "quota-429-no-body": (lambda request: httpx.Response(429), "quota"),
    "quota-resource-exhausted-on-400": (
        _answers(400, {"error": {"code": 400, "status": "RESOURCE_EXHAUSTED", "message": GOOGLE_WORDS}}), "quota"),
    "denied-401": (_answers(401, {"error": {"status": "UNAUTHENTICATED", "message": GOOGLE_WORDS}}), "denied"),
    "denied-403": (_answers(403, {"error": {"status": "PERMISSION_DENIED", "message": GOOGLE_WORDS}}), "denied"),
    "timeout-no-answer": (_raises(httpx.ReadTimeout), "timeout"),
    "timeout-network": (_raises(httpx.ConnectError), "timeout"),
    # An invalid or expired key comes back as 400 INVALID_ARGUMENT, with the key's problem in the details.
    "denied-400-api-key-invalid": (_answers(400, {"error": {
        "code": 400, "status": "INVALID_ARGUMENT", "message": GOOGLE_WORDS,
        "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "API_KEY_INVALID"}]}}), "denied"),
    "denied-400-api-key-expired": (_answers(400, {"error": {
        "code": 400, "status": "INVALID_ARGUMENT", "message": GOOGLE_WORDS,
        "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "API_KEY_EXPIRED"}]}}), "denied"),
    "denied-by-error-status": (_answers(400, {"error": {"status": "PERMISSION_DENIED", "message": GOOGLE_WORDS}}),
                               "denied"),
    "quota-by-error-status-on-500": (
        _answers(500, {"error": {"status": "RESOURCE_EXHAUSTED", "message": GOOGLE_WORDS}}), "quota"),
    "upstream-500": (_answers(500, {"error": {"status": "INTERNAL", "message": GOOGLE_WORDS}}), "upstream"),
    "upstream-400": (_answers(400, {"error": {"status": "INVALID_ARGUMENT", "message": GOOGLE_WORDS}}), "upstream"),
    "upstream-no-token": (_answers(200, {}), "upstream"),
    "upstream-not-json": (lambda request: httpx.Response(200, text="<html>"), "upstream"),
}


@pytest.mark.parametrize(("google", "reason"), GOOGLE_FAILURES.values(), ids=GOOGLE_FAILURES.keys())
def test_each_google_failure_opens_on_openai_with_its_reason_in_the_row_and_the_log(
    client, auth_headers, mock_transport, gemini_on, caplog, google, reason,
):
    caplog.set_level("INFO")
    rows, calls = [], []
    mock_transport(_with_table(rows, _gemini_backend(calls, google=google)))
    res = _start(client, auth_headers, providers=["openai", "gemini"])
    assert res.status_code == 200
    assert res.json()["provider"] == "openai"
    assert _kinds(calls) == ["moderation", "google", "openai"]  # Google was asked, and failed as staged
    assert rows == [_row(fallback_reason=reason)]
    assert f"plantao_reserve_used reason={reason}" in caplog.text
    assert GOOGLE_WORDS not in caplog.text


def test_google_silent_past_its_five_seconds_is_a_timeout(
    client, auth_headers, mock_transport, gemini_on, monkeypatch, caplog,
):
    caplog.set_level("INFO")
    rows, calls = [], []
    mock_transport(_with_table(rows, _gemini_backend(calls, google=_google_answering_after(5.1, monkeypatch))))
    res = _start(client, auth_headers, providers=["openai", "gemini"])
    assert res.json()["provider"] == "openai"
    assert rows == [_row(fallback_reason="timeout")]
    assert "plantao_reserve_used reason=timeout" in caplog.text


def test_a_plantao_that_opens_on_gemini_has_no_reason_and_logs_no_reserve(
    client, auth_headers, mock_transport, gemini_on, caplog,
):
    caplog.set_level("INFO")
    rows = []
    mock_transport(_with_table(rows, _gemini_backend([])))
    res = _start(client, auth_headers, providers=["openai", "gemini"])
    assert res.json()["provider"] == "gemini"
    assert rows == [_row(provider="gemini", model="gemini-4-live", fallback_reason=None)]
    assert "plantao_reserve_used" not in caplog.text


def test_a_retomada_that_opens_on_gemini_again_clears_the_reason(client, auth_headers, mock_transport, gemini_on):
    # The Plantão went to the reserve (Google's quota was over) and talked 45 s; Google is back for the Retomada.
    rows = [_row(fallback_reason="quota", seconds_used=45, last_heartbeat_at="2026-12-11T13:00:45+00:00")]
    mock_transport(_with_table(rows, _gemini_backend([])))
    res = _start(client, auth_headers, providers=["openai", "gemini"])
    assert res.json()["provider"] == "gemini"
    assert rows == [_row(provider="gemini", model="gemini-4-live", fallback_reason=None, seconds_used=45,
                         last_heartbeat_at="2026-12-11T13:00:45+00:00")]


def test_a_retomada_that_falls_to_the_reserve_writes_its_own_reason(client, auth_headers, mock_transport, gemini_on):
    rows = [_row(provider="gemini", model="gemini-4-live", fallback_reason=None, seconds_used=45)]
    mock_transport(_with_table(rows, _gemini_backend([], google=_answers(403, {"error": {"status": "PERMISSION_DENIED"}}))))
    res = _start(client, auth_headers, providers=["openai", "gemini"])
    assert res.json()["provider"] == "openai"
    assert rows == [_row(fallback_reason="denied", seconds_used=45)]


@pytest.mark.parametrize("providers", [["openai"], ["openai", "gemini"]], ids=["as-the-app-sends-it", "gemini-listed"])
def test_the_apps_own_reserve_is_recorded_as_client_without_asking_google(
    client, auth_headers, mock_transport, gemini_on, caplog, providers,
):
    # The app's Gemini session did not connect: it asks again for the same Plantão on OpenAI only (ADR 0004).
    caplog.set_level("INFO")
    rows = [_row(provider="gemini", model="gemini-4-live", fallback_reason=None, seconds_used=45)]
    calls = []
    mock_transport(_with_table(rows, _gemini_backend(calls)))
    res = _start(client, auth_headers, providers=providers, openaiOnly=True)
    assert res.status_code == 200
    assert res.json()["provider"] == "openai"
    assert "google" not in _kinds(calls)
    assert rows == [_row(fallback_reason="client", seconds_used=45)]
    assert "plantao_reserve_used reason=client" in caplog.text


def test_a_plantao_on_openai_by_choice_is_no_reserve(client, auth_headers, mock_transport, gemini_on, caplog):
    # A phone that cannot drive Gemini: OpenAI was the choice, not a reserve.
    caplog.set_level("INFO")
    rows, calls = [], []
    mock_transport(_with_table(rows, _gemini_backend(calls)))
    res = _start(client, auth_headers, providers=["openai"])
    assert res.json()["provider"] == "openai"
    assert "google" not in _kinds(calls)
    assert rows == [_row(fallback_reason=None)]
    assert "plantao_reserve_used" not in caplog.text


def test_the_reserve_still_opens_when_its_trace_fails(client, auth_headers, mock_transport, gemini_on, caplog):
    caplog.set_level("INFO")
    calls = []
    google = _answers(429, {"error": {"status": "RESOURCE_EXHAUSTED"}})
    mock_transport(_with_table([], _gemini_backend(calls, google=google), fails=True))
    res = _start(client, auth_headers, providers=["openai", "gemini"])
    assert res.status_code == 200
    assert res.json()["clientSecret"] == "ek_live_abc"
    assert "plantao_reserve_used reason=quota" in caplog.text
    assert "plantao: session not traced" in caplog.text


def test_open_ai_only_outside_the_contract_is_refused(client, auth_headers, mock_transport, gemini_on):
    mock_transport(_with_table([], _gemini_backend([])))
    assert _start(client, auth_headers, providers=["openai"], openaiOnly="sim").status_code == 422


# Google's own status in the log line, not the one the route would have answered (502/504): the owner reads it on Fly
# to tell a 429 from a 403. A failure with no answer from Google has no status.
GOOGLE_STATUS_IN_LOG = {
    "quota-429": (GOOGLE_FAILURES["quota-429"][0], "quota", "429"),
    "denied-403": (GOOGLE_FAILURES["denied-403"][0], "denied", "403"),
    "upstream-500": (GOOGLE_FAILURES["upstream-500"][0], "upstream", "500"),
    "upstream-no-token": (GOOGLE_FAILURES["upstream-no-token"][0], "upstream", "200"),
    "timeout-network": (GOOGLE_FAILURES["timeout-network"][0], "timeout", "-"),
}


@pytest.mark.parametrize(("google", "reason", "status"), GOOGLE_STATUS_IN_LOG.values(), ids=GOOGLE_STATUS_IN_LOG.keys())
def test_the_reserve_log_carries_googles_own_status(
    client, auth_headers, mock_transport, gemini_on, caplog, google, reason, status,
):
    caplog.set_level("INFO")
    mock_transport(_with_table([], _gemini_backend([], google=google)))
    assert _start(client, auth_headers, providers=["openai", "gemini"]).json()["provider"] == "openai"
    assert f"plantao_reserve_used reason={reason} google_status={status}" in caplog.text


@pytest.mark.parametrize("env", [
    {"GEMINI_LIVE_USER_IDS": "00000000-0000-0000-0000-00000000beef"},  # another account on the list, not this one
    {"GEMINI_API_KEY": ""},  # no key: Gemini is off for everyone
], ids=["account-not-on-gemini", "no-gemini-key"])
def test_open_ai_only_from_an_account_that_would_be_on_openai_anyway_is_no_reserve(
    client, auth_headers, mock_transport, gemini_on, monkeypatch, caplog, env,
):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    caplog.set_level("INFO")
    rows, calls = [], []
    mock_transport(_with_table(rows, _gemini_backend(calls)))
    res = _start(client, auth_headers, providers=["openai"], openaiOnly=True)
    assert res.json()["provider"] == "openai"
    assert "google" not in _kinds(calls)
    assert rows == [_row(fallback_reason=None)]
    assert "plantao_reserve_used" not in caplog.text
