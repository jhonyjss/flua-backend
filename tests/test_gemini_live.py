"""Gemini Live as an alternative voice provider for the app's guided lesson (flueai-app
docs/specs/2026-12-08-gemini-live.md, seam 1; ADR 0002). POST /api/realtime/session picks the provider;
Google's HTTP is mocked at the boundary."""
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.core.config import get_settings
from tests.test_guided_lesson import USER_ID, _backend, _body

GEMINI_KEY = "gemini-test-key-do-not-leak"
TOKEN_URL = "https://generativelanguage.googleapis.com/v1beta/auth_tokens"
EPHEMERAL_TOKEN = "auth_tokens/eph-abc123"


@pytest.fixture()
def gemini_env(monkeypatch):
    """A QA account on the list, a Gemini key, and an explicit voice and language."""
    monkeypatch.setenv("GEMINI_API_KEY", GEMINI_KEY)
    monkeypatch.setenv("GEMINI_LIVE_USER_IDS", f"11111111-1111-1111-1111-111111111111, {USER_ID}")
    monkeypatch.setenv("GEMINI_LIVE_VOICE", "Aoede")
    monkeypatch.setenv("GEMINI_LIVE_LANGUAGE_CODE", "pt-BR")
    get_settings.cache_clear()


def _with_google(calls, *, google=None, **backend):
    """Supabase and OpenAI as in the guided-lesson tests (a Pro subscriber by default), plus Google's
    auth_tokens endpoint. `calls` collects ("google", request) and ("openai", body)."""
    backend.setdefault("plan_level", "pro_monthly")
    rest = _backend(calls=calls, **backend)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "generativelanguage.googleapis.com":
            calls.append(("google", request))
            if google is not None:
                return google(request)
            return httpx.Response(200, json={"name": EPHEMERAL_TOKEN})
        return rest(request)

    return handler


def _kinds(calls):
    return [kind for kind, _ in calls]


def _gemini_body(**patch):
    return _body(voiceProviders=["openai", "gemini"], **patch)


def test_listed_account_with_a_gemini_capable_app_gets_a_gemini_token(
    client, auth_headers, mock_transport, gemini_env,
):
    calls = []
    mock_transport(_with_google(calls))
    res = client.post("/api/realtime/session", json=_gemini_body(), headers=auth_headers)
    assert res.status_code == 200
    data = res.json()
    assert data["provider"] == "gemini"
    assert data["clientSecret"] == EPHEMERAL_TOKEN
    assert data["model"] == "gemini-4-live"
    assert _kinds(calls) == ["google"]


def _assert_stays_on_openai(res, calls):
    assert res.status_code == 200
    data = res.json()
    assert data["provider"] == "openai"
    assert data["clientSecret"] == "ek_live_abc"
    assert _kinds(calls) == ["openai"]


def test_account_off_the_list_stays_on_openai(client, auth_headers, mock_transport, gemini_env, monkeypatch):
    monkeypatch.setenv("GEMINI_LIVE_USER_IDS", "11111111-1111-1111-1111-111111111111")
    get_settings.cache_clear()
    calls = []
    mock_transport(_with_google(calls))
    _assert_stays_on_openai(client.post("/api/realtime/session", json=_gemini_body(), headers=auth_headers), calls)


def test_empty_list_sends_everyone_to_openai(client, auth_headers, mock_transport, gemini_env, monkeypatch):
    monkeypatch.setenv("GEMINI_LIVE_USER_IDS", "")
    get_settings.cache_clear()
    calls = []
    mock_transport(_with_google(calls))
    _assert_stays_on_openai(client.post("/api/realtime/session", json=_gemini_body(), headers=auth_headers), calls)


@pytest.mark.parametrize("providers", [None, ["openai"]], ids=["old-build", "openai-only"])
def test_listed_account_whose_app_cannot_drive_gemini_stays_on_openai(
    client, auth_headers, mock_transport, gemini_env, providers,
):
    calls = []
    mock_transport(_with_google(calls))
    body = _body() if providers is None else _body(voiceProviders=providers)
    _assert_stays_on_openai(client.post("/api/realtime/session", json=body, headers=auth_headers), calls)


def test_without_a_gemini_key_the_listed_account_stays_on_openai(
    client, auth_headers, mock_transport, gemini_env, monkeypatch,
):
    monkeypatch.setenv("GEMINI_API_KEY", "")
    get_settings.cache_clear()
    calls = []
    mock_transport(_with_google(calls))
    _assert_stays_on_openai(client.post("/api/realtime/session", json=_gemini_body(), headers=auth_headers), calls)


@pytest.mark.parametrize("mode", ["lesson", "free_practice"])
def test_lesson_and_free_practice_never_go_to_gemini(client, auth_headers, mock_transport, gemini_env, mode):
    calls = []
    mock_transport(_with_google(calls, role="admin"))  # admin: free practice is still open to them
    body = {"mode": mode, "studentName": "Jhony", "voiceProviders": ["openai", "gemini"]}
    _assert_stays_on_openai(client.post("/api/realtime/session", json=body, headers=auth_headers), calls)


def test_unknown_voice_provider_is_refused(client, auth_headers, mock_transport, gemini_env):
    calls = []
    mock_transport(_with_google(calls))
    res = client.post("/api/realtime/session", json=_body(voiceProviders=["openai", "elevenlabs"]), headers=auth_headers)
    assert res.status_code == 422
    assert calls == []


# ── Same access rules as OpenAI, checked before any call to Google ────────────


@pytest.mark.parametrize(
    ("backend", "code"),
    [
        ({"consumed": 10 * 60}, "lesson_time_expired"),
        ({"plan_level": "starter_monthly", "month_consumed": 60 * 60}, "voice_minutes_exhausted"),
        ({"plan_level": None, "claim_result": {"granted": False, "lessonIds": ["a", "b", "c"]}}, "guided_trial_used"),
    ],
    ids=["lesson-time-spent", "month-spent", "trials-used"],
)
def test_access_refused_before_any_call_to_google(
    client, auth_headers, mock_transport, gemini_env, backend, code,
):
    calls = []
    mock_transport(_with_google(calls, **backend))
    res = client.post("/api/realtime/session", json=_gemini_body(), headers=auth_headers)
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == code
    assert "google" not in _kinds(calls)


# ── The token request: one use, the Flua setup locked ─────────────────────────


def test_token_is_one_use_and_locks_model_voice_instructions_tool_and_turns(
    client, auth_headers, mock_transport, gemini_env,
):
    calls = []
    mock_transport(_with_google(calls))
    res = client.post("/api/realtime/session", json=_gemini_body(), headers=auth_headers)
    assert res.status_code == 200

    request = next(req for kind, req in calls if kind == "google")
    assert str(request.url) == TOKEN_URL  # the key travels in the header, never in the URL
    assert request.headers["x-goog-api-key"] == GEMINI_KEY
    assert request.extensions["timeout"]["read"] == 18.0  # the Plantão's shorter wait does not reach the lesson
    sent = json.loads(request.content)

    assert sent["uses"] == 1
    setup = sent["bidiGenerateContentSetup"]
    assert setup["model"] == "models/gemini-4-live"
    assert setup["generationConfig"] == {
        "responseModalities": ["AUDIO"],
        "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": "Aoede"}}, "languageCode": "pt-BR"},
    }
    # Flua's guided-lesson instructions, the same ones the response carries.
    instructions = setup["systemInstruction"]["parts"][0]["text"]
    assert instructions == res.json()["instructions"]
    assert len(setup["systemInstruction"]["parts"]) == 1  # the Plantão's voice note does not reach the lesson
    assert "id=c-my-name-is" in instructions and "Diga o seu nome para a Flua." in instructions
    # registrar_resultado, blocking: Flua waits for the app's answer before she goes on (review, 08/12).
    [declaration] = setup["tools"][0]["functionDeclarations"]
    assert declaration["name"] == "registrar_resultado"
    assert declaration["behavior"] == "BLOCKING"
    # BLOCKING holds only in the default or MINIMAL thinking mode: no thinkingConfig is set.
    assert "thinkingConfig" not in setup["generationConfig"]
    params = declaration["parameters"]
    assert params["required"] == ["item_id", "etapa", "resultado", "o_que_ouviu"]
    assert params["properties"]["resultado"]["enum"] == ["correto", "parcial", "incorreto", "fora_do_roteiro"]
    assert params["properties"]["etapa"]["enum"] == ["repetir", "sozinho", "cena", "memoria"]
    # The app owns the turns: no automatic voice detection.
    assert setup["realtimeInputConfig"] == {"automaticActivityDetection": {"disabled": True}}
    assert setup["inputAudioTranscription"] == {}
    assert setup["outputAudioTranscription"] == {}
    assert setup["contextWindowCompression"] == {"slidingWindow": {}}
    # Every field above is locked; sessionResumption stays with the app so a resumption can carry its handle.
    assert set(sent["fieldMask"].split(",")) == {
        "model", "generationConfig", "systemInstruction", "tools", "realtimeInputConfig",
        "inputAudioTranscription", "outputAudioTranscription", "contextWindowCompression",
    }
    assert "sessionResumption" not in sent["fieldMask"]


def test_token_expires_in_30_minutes_and_must_open_a_session_within_1(
    client, auth_headers, mock_transport, gemini_env,
):
    calls = []
    mock_transport(_with_google(calls))
    before = datetime.now(UTC)
    client.post("/api/realtime/session", json=_gemini_body(), headers=auth_headers)
    after = datetime.now(UTC)

    sent = json.loads(next(req for kind, req in calls if kind == "google").content)
    expire = datetime.fromisoformat(sent["expireTime"])
    new_session = datetime.fromisoformat(sent["newSessionExpireTime"])
    assert sent["expireTime"].endswith("Z") and sent["newSessionExpireTime"].endswith("Z")  # RFC 3339, UTC
    assert before + timedelta(minutes=30) - timedelta(seconds=1) <= expire <= after + timedelta(minutes=30)
    assert before + timedelta(minutes=1) - timedelta(seconds=1) <= new_session <= after + timedelta(minutes=1)


def test_empty_language_code_is_left_out_of_the_token(
    client, auth_headers, mock_transport, gemini_env, monkeypatch,
):
    monkeypatch.setenv("GEMINI_LIVE_LANGUAGE_CODE", "")
    get_settings.cache_clear()
    calls = []
    mock_transport(_with_google(calls))
    client.post("/api/realtime/session", json=_gemini_body(), headers=auth_headers)
    sent = json.loads(next(req for kind, req in calls if kind == "google").content)
    assert sent["bidiGenerateContentSetup"]["generationConfig"]["speechConfig"] == {
        "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": "Aoede"}},
    }


# ── Google failures: same codes and messages as OpenAI, never a silent fallback ──


@pytest.mark.parametrize("status", [500, 503, 400, 403])
def test_google_error_is_a_502_without_falling_back_to_openai(
    client, auth_headers, mock_transport, gemini_env, status,
):
    calls = []
    google = lambda request: httpx.Response(status, json={"error": {"message": f"echo {GEMINI_KEY}"}})
    mock_transport(_with_google(calls, google=google))
    res = client.post("/api/realtime/session", json=_gemini_body(), headers=auth_headers)
    assert res.status_code == 502
    assert res.json()["detail"] == "O serviço de voz retornou um erro. Tente novamente em instantes."
    assert "openai" not in _kinds(calls)
    assert GEMINI_KEY not in res.text


def test_google_rate_limit_answers_as_openai_rate_limit_does(
    client, auth_headers, mock_transport, gemini_env, monkeypatch,
):
    # A 429 from Google is no retry and no fallback: the app gets what a 429 from OpenAI gives it.
    calls = []
    google = lambda request: httpx.Response(429, json={"error": {"status": "RESOURCE_EXHAUSTED"}})
    mock_transport(_with_google(calls, google=google))
    on_gemini = client.post("/api/realtime/session", json=_gemini_body(), headers=auth_headers)

    monkeypatch.setenv("GEMINI_LIVE_USER_IDS", "")
    get_settings.cache_clear()
    rest = _backend(plan_level="pro_monthly")
    openai_calls = []

    def openai_rate_limited(request):
        if "client_secrets" in request.url.path:
            openai_calls.append(request)
            return httpx.Response(429, json={"error": {"code": "rate_limit_exceeded"}})
        return rest(request)

    mock_transport(openai_rate_limited)
    on_openai = client.post("/api/realtime/session", json=_gemini_body(), headers=auth_headers)

    assert _kinds(calls) == ["google"]
    assert len(openai_calls) == 1
    assert on_gemini.status_code == on_openai.status_code == 502
    assert on_gemini.json()["detail"] == on_openai.json()["detail"] == (
        "O serviço de voz retornou um erro. Tente novamente em instantes."
    )


def test_google_timeout_is_a_504_without_falling_back_to_openai(client, auth_headers, mock_transport, gemini_env):
    calls = []

    def google(request):
        raise httpx.ReadTimeout("timed out", request=request)

    mock_transport(_with_google(calls, google=google))
    res = client.post("/api/realtime/session", json=_gemini_body(), headers=auth_headers)
    assert res.status_code == 504
    assert res.json()["detail"] == "O serviço de voz está temporariamente indisponível. Tente novamente."
    assert "openai" not in _kinds(calls)


@pytest.mark.parametrize("payload", [{}, {"name": ""}, {"expireTime": "2026-12-08T12:30:00Z"}], ids=["empty", "blank", "no-name"])
def test_google_answer_without_a_token_is_a_502(client, auth_headers, mock_transport, gemini_env, payload):
    calls = []
    mock_transport(_with_google(calls, google=lambda request: httpx.Response(200, json=payload)))
    res = client.post("/api/realtime/session", json=_gemini_body(), headers=auth_headers)
    assert res.status_code == 502
    assert "openai" not in _kinds(calls)


def test_key_never_reaches_the_app_and_logs_carry_only_provider_and_model(
    client, auth_headers, mock_transport, gemini_env, caplog,
):
    calls = []
    mock_transport(_with_google(calls))
    with caplog.at_level("DEBUG"):
        res = client.post("/api/realtime/session", json=_gemini_body(), headers=auth_headers)
    assert res.status_code == 200
    assert GEMINI_KEY not in res.text
    logs = caplog.text
    assert "provider=gemini" in logs and "model=gemini-4-live" in logs
    assert GEMINI_KEY not in logs
    assert EPHEMERAL_TOKEN not in logs
    assert "Diga o seu nome para a Flua." not in logs  # no instructions or transcript text either


def test_pipeline_mode_mints_nothing_even_for_a_listed_account(client, auth_headers, mock_transport, gemini_env):
    calls = []
    mock_transport(_with_google(calls))
    res = client.post("/api/realtime/session", json=_gemini_body(pipelineMode=True), headers=auth_headers)
    assert res.status_code == 200
    assert res.json()["provider"] == "openai"
    assert res.json()["clientSecret"] is None
    assert "google" not in _kinds(calls) and "openai" not in _kinds(calls)
