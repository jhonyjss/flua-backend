"""POST /api/realtime/learner-transcript: the Transcrição de conferência of a Gemini guided-lesson turn
(flueai-app docs/specs/2026-12-08-gemini-transcricao-conferencia.md, seam A; ADR 0003). OpenAI's and
Supabase's HTTP are mocked at the boundary."""
import logging
import time

import httpx
import jwt
import pytest

from app.core.config import get_settings
from tests.conftest import JWT_SECRET
from tests.test_guided_lesson import LESSON, TAKEN, USER_ID, _backend

URL = f"/api/realtime/learner-transcript?lessonId={LESSON}"
TRANSCRIPTIONS = "https://api.openai.com/v1/audio/transcriptions"
PCM = b"\x01\x02" * 16000  # 1 s of 16 kHz, 16-bit mono
HEARD = "I is Ana."


@pytest.fixture()
def gemini_env(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-test-key")
    monkeypatch.setenv("GEMINI_LIVE_USER_IDS", USER_ID)
    get_settings.cache_clear()


@pytest.fixture()
def named_auth(auth_headers):
    """A session token whose account is called "Teste" (Supabase keeps the name in user_metadata)."""
    claims = {"sub": USER_ID, "email": "teste@test.dev", "aud": "authenticated", "exp": int(time.time()) + 3600,
              "user_metadata": {"full_name": "Teste da Silva"}}
    return {"Authorization": f"Bearer {jwt.encode(claims, JWT_SECRET, algorithm='HS256')}"}


def _with_openai(calls, *, openai=None, **backend):
    """Supabase as in the guided-lesson tests (a Pro subscriber by default), plus OpenAI's transcriptions
    endpoint. `calls` collects ("transcribe", request)."""
    backend.setdefault("plan_level", "pro_monthly")
    rest = _backend(calls=calls, **backend)

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == TRANSCRIPTIONS:
            calls.append(("transcribe", request))
            if openai is not None:
                return openai(request)
            return httpx.Response(200, json={"text": HEARD})
        return rest(request)

    return handler


def _post(client, auth_headers, body=PCM, url=URL):
    headers = {**auth_headers, "Content-Type": "application/octet-stream"}
    return client.post(url, content=body, headers=headers)


def _transcribe_calls(calls):
    return [request for kind, request in calls if kind == "transcribe"]


def test_a_listed_account_gets_the_unbiased_transcript(client, named_auth, mock_transport, gemini_env):
    calls = []
    mock_transport(_with_openai(calls))
    # A name in the URL is not read: the access log keeps URLs, and the account already has its name.
    res = _post(client, named_auth, url=f"{URL}&studentName=Outro")
    assert res.status_code == 200
    assert res.json() == {"text": HEARD}

    [request] = _transcribe_calls(calls)
    body = request.content
    # The same model and prompt as the OpenAI session's transcription; the prompt never names the phrase.
    assert b'name="model"\r\n\r\ngpt-4o-transcribe\r\n' in body
    assert b"estudante brasileiro chamado Teste" in body
    assert b"Transcreva fielmente as palavras realmente ditas" in body
    assert b'name="language"' not in body
    # A 16 kHz mono 16-bit WAV of exactly the turn's audio.
    wav = body[body.index(b"RIFF"):]
    assert wav[8:16] == b"WAVEfmt "
    assert int.from_bytes(wav[22:24], "little") == 1
    assert int.from_bytes(wav[24:28], "little") == 16000
    assert int.from_bytes(wav[34:36], "little") == 16
    assert wav[44:44 + len(PCM)] == PCM


def test_an_account_off_the_list_is_refused_before_openai(
    client, auth_headers, mock_transport, gemini_env, monkeypatch,
):
    monkeypatch.setenv("GEMINI_LIVE_USER_IDS", "11111111-1111-1111-1111-111111111111")
    get_settings.cache_clear()
    calls = []
    mock_transport(_with_openai(calls))
    res = _post(client, auth_headers)
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "gemini_not_enabled"
    assert _transcribe_calls(calls) == []


def test_without_access_to_the_lesson_it_is_refused_before_openai(client, auth_headers, mock_transport, gemini_env):
    calls = []
    mock_transport(_with_openai(calls, plan_level=None, trial_lessons=TAKEN))
    res = _post(client, auth_headers)
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "guided_trial_used"
    assert [kind for kind, _ in calls] == []  # no trial claimed, no OpenAI


def test_a_trial_lesson_already_taken_passes_without_claiming_again(client, auth_headers, mock_transport, gemini_env):
    calls = []
    mock_transport(_with_openai(calls, plan_level=None, trial_lessons=[LESSON]))
    assert _post(client, auth_headers).status_code == 200
    assert [kind for kind, _ in calls] == ["transcribe"]


def test_a_trial_lesson_not_taken_yet_is_refused_and_never_claimed(client, auth_headers, mock_transport, gemini_env):
    calls = []
    mock_transport(_with_openai(calls, plan_level=None, trial_lessons=TAKEN[:1]))
    res = _post(client, auth_headers)
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "guided_lesson_unavailable"
    assert [kind for kind, _ in calls] == []


def test_a_spent_lesson_is_refused_before_openai(client, auth_headers, mock_transport, gemini_env):
    calls = []
    mock_transport(_with_openai(calls, consumed=10 * 60))
    res = _post(client, auth_headers)
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "lesson_time_expired"
    assert _transcribe_calls(calls) == []


@pytest.mark.parametrize(
    ("body", "url", "status"),
    [
        (b"", URL, 422),
        (b"\x01\x02\x03", URL, 422),  # half a sample: cut audio
        (b"\x00" * 480_002, URL, 413),  # more than 15 s
        (PCM, "/api/realtime/learner-transcript", 422),  # no lesson
        (PCM, "/api/realtime/learner-transcript?lessonId=Fund%20U1", 422),
    ],
)
def test_a_bad_request_never_reaches_openai(client, auth_headers, mock_transport, gemini_env, body, url, status):
    calls = []
    mock_transport(_with_openai(calls))
    assert _post(client, auth_headers, body=body, url=url).status_code == status
    assert _transcribe_calls(calls) == []


def test_a_streamed_body_past_15_s_is_cut_off_without_a_declared_length(
    client, auth_headers, mock_transport, gemini_env,
):
    calls = []
    mock_transport(_with_openai(calls))

    def chunks():
        for _ in range(16):
            yield b"\x00" * 32_000  # 1 s each, sent chunked (no Content-Length)

    headers = {**auth_headers, "Content-Type": "application/octet-stream"}
    assert client.post(URL, content=chunks(), headers=headers).status_code == 413
    assert _transcribe_calls(calls) == []


def test_fifteen_seconds_is_still_accepted(client, auth_headers, mock_transport, gemini_env):
    calls = []
    mock_transport(_with_openai(calls))
    assert _post(client, auth_headers, body=b"\x00" * 480_000).status_code == 200


def test_openai_failures_are_502_and_a_timeout_504(client, auth_headers, mock_transport, gemini_env):
    mock_transport(_with_openai([], openai=lambda request: httpx.Response(500, json={"error": "boom"})))
    assert _post(client, auth_headers).status_code == 502

    mock_transport(_with_openai([], openai=lambda request: httpx.Response(200, text="not json")))
    assert _post(client, auth_headers).status_code == 502

    def slow(request):
        raise httpx.ReadTimeout("slow", request=request)

    mock_transport(_with_openai([], openai=slow))
    assert _post(client, auth_headers).status_code == 504

    def refused(request):
        raise httpx.ConnectError("refused", request=request)

    mock_transport(_with_openai([], openai=refused))
    assert _post(client, auth_headers).status_code == 502


def test_the_log_never_carries_what_the_learner_said(client, auth_headers, mock_transport, gemini_env, caplog):
    mock_transport(_with_openai([]))
    with caplog.at_level(logging.DEBUG):
        assert _post(client, auth_headers).status_code == 200
    assert "learner transcript" in caplog.text
    assert HEARD not in caplog.text
