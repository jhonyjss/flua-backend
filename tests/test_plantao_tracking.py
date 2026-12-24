"""The trace of each Plantão (flueai-app docs/specs/2026-12-11-plantao-memoria-rastreio-limites.md, ticket B1):
one row per sessionId in plantao_sessions (flueai migration 20261211_plantao_sessions.sql), born when the session
opens and updated by its beats. Seams: POST /api/realtime/session (mode "plantao") and POST /api/plantao/heartbeat.
Supabase, OpenAI and Google are faked at the HTTP boundary."""
import asyncio
import json
from datetime import UTC, datetime

import httpx
import pytest

from app.core.config import get_settings
from tests.test_plantao import (
    SESSION,
    SESSION_ID,
    USER_ID,
    _beat,
    _plantao,
    _session_backend,
    _time_backend,
)
from tests.test_plantao_gemini import GEMINI_KEY, _backend as _gemini_backend

# What the table's DEFAULT now() wrote when the row was born.
STARTED = "2026-12-11T13:00:00+00:00"
OTHER_USER = "00000000-0000-0000-0000-000000000002"


def _sessions_table(rows: list[dict], *, fails: bool = False):
    """plantao_sessions as PostgREST serves it. An upsert on (user_id, session_id) inserts the row (started_at from
    the table's default, seconds_used 0, no beat yet) or, with merge-duplicates, updates only the columns it sends; a
    conflict target that is not the primary key is refused, as Postgres does. A PATCH updates the rows its filters
    match and returns them. Any other table: None."""

    def handle(request: httpx.Request) -> httpx.Response | None:
        if not request.url.path.endswith("/plantao_sessions"):
            return None
        if fails:
            return httpx.Response(500, json={"message": "down"})
        if request.method == "POST":
            if request.url.params.get("on_conflict") != "user_id,session_id":
                return httpx.Response(400, json={"code": "42P10", "message": "no unique constraint matching"})
            sent = json.loads(request.content)
            row = next((r for r in rows if (r["user_id"], r["session_id"]) == (sent["user_id"], sent["session_id"])), None)
            if row is None:
                rows.append({"started_at": STARTED, "seconds_used": 0, "last_heartbeat_at": None, **sent})
            elif "merge-duplicates" in request.headers.get("prefer", ""):
                row.update(sent)
            return httpx.Response(201, json=[])
        if request.method in ("GET", "PATCH"):
            params = request.url.params
            matched = [r for r in rows if params.get("user_id") == f"eq.{r['user_id']}"
                       and params.get("session_id") == f"eq.{r['session_id']}"]
            if request.method == "GET":
                return httpx.Response(200, json=matched)
            for row in matched:
                row.update(json.loads(request.content))
            return httpx.Response(200, json=matched)
        return httpx.Response(405)

    return handle


def _with_table(rows, inner, **table):
    table_handler = _sessions_table(rows, **table)

    def handler(request: httpx.Request) -> httpx.Response:
        return table_handler(request) or inner(request)

    return handler


def _with_slow_table(rows, inner, seconds, monkeypatch):
    """As _with_table, with plantao_sessions answering once `seconds` passed on the event loop's clock, which is
    moved, not waited for. A write the backend gives up on is cancelled before it changes the table."""
    table = _sessions_table(rows)

    async def handler(request: httpx.Request) -> httpx.Response:
        if not request.url.path.endswith("/plantao_sessions"):
            return inner(request)
        loop = asyncio.get_running_loop()
        now = loop.time
        monkeypatch.setattr(loop, "time", lambda: now() + seconds)
        for _ in range(5):  # let the loop run whatever timer is due by now
            await asyncio.sleep(0)
        return table(request)

    return handler


def _start(client, auth_headers, *, providers=None, **plantao_patch):
    body = {"mode": "plantao", "studentName": "Jhony", "voice": "marin", "plantao": _plantao(**plantao_patch)}
    if providers is not None:
        body["voiceProviders"] = list(providers)
    return client.post("/api/realtime/session", json=body, headers=auth_headers)


def _row(**patch):
    """The row of SESSION_ID as the session writes it (before any beat). fallback_reason: None unless the Plantão went
    to the reserve on OpenAI (ADR 0005)."""
    return {
        "user_id": USER_ID, "session_id": SESSION_ID, "started_at": STARTED, "provider": "openai",
        "model": "gpt-realtime-2.1-mini", "target_language": "en", "language": "en", "level": "basic", "topic": "Viagem para Lisboa",
        "seconds_used": 0, "last_heartbeat_at": None, "fallback_reason": None, **patch,
    }


@pytest.fixture()
def gemini_on(monkeypatch):
    """Gemini for the test account (the list), with a key."""
    monkeypatch.setenv("GEMINI_API_KEY", GEMINI_KEY)
    monkeypatch.setenv("GEMINI_LIVE_USER_IDS", USER_ID)
    monkeypatch.delenv("GEMINI_PLANTAO_ALL", raising=False)
    get_settings.cache_clear()


# ── The row is born with the session ──────────────────────────────────────────


def test_a_plantao_on_openai_leaves_one_row_with_who_when_provider_language_level_and_topic(
    client, auth_headers, mock_transport,
):
    rows = []
    mock_transport(_with_table(rows, _session_backend(plan_level="pro_monthly")))
    res = _start(client, auth_headers, topic="Entrevista de emprego", language="pt", level="intermediate")
    assert res.status_code == 200
    assert rows == [_row(topic="Entrevista de emprego", language="pt", level="intermediate")]


def test_a_plantao_on_gemini_records_the_gemini_model(client, auth_headers, mock_transport, gemini_on):
    rows = []
    mock_transport(_with_table(rows, _gemini_backend([])))
    res = _start(client, auth_headers, providers=["openai", "gemini"])
    assert res.json()["provider"] == "gemini"
    assert rows == [_row(provider="gemini", model="gemini-4-live")]


def test_the_reserve_on_openai_is_recorded_as_openai(client, auth_headers, mock_transport, gemini_on):
    rows = []
    google_down = lambda request: httpx.Response(500, json={"error": {"message": "down"}})  # noqa: E731
    mock_transport(_with_table(rows, _gemini_backend([], google=google_down)))
    res = _start(client, auth_headers, providers=["openai", "gemini"])
    assert res.json()["provider"] == "openai"
    assert rows == [_row(fallback_reason="upstream")]  # Google's 500 (ADR 0005)


def test_a_resumption_on_another_provider_keeps_the_start_and_the_seconds(
    client, auth_headers, mock_transport, gemini_on,
):
    # The Plantão opened on Gemini and talked 45 s; the app's reserve (or a Retomada) asks again on OpenAI only.
    rows = [_row(provider="gemini", model="gemini-4-live", seconds_used=45,
                 last_heartbeat_at="2026-12-11T13:00:45+00:00")]
    mock_transport(_with_table(rows, _gemini_backend([])))
    res = _start(client, auth_headers, providers=["openai"])
    assert res.json()["provider"] == "openai"
    assert rows == [_row(seconds_used=45, last_heartbeat_at="2026-12-11T13:00:45+00:00")]


def test_another_accounts_plantao_with_the_same_id_is_left_alone(client, auth_headers, mock_transport):
    theirs = _row(user_id=OTHER_USER, provider="gemini", model="gemini-4-live", seconds_used=300)
    rows = [dict(theirs)]
    mock_transport(_with_table(rows, _session_backend(plan_level="pro_monthly")))
    assert _start(client, auth_headers).status_code == 200
    assert rows == [theirs, _row()]


@pytest.mark.parametrize(
    ("account", "status"),
    [({"free_consumed": 300}, 403), ({"plan_level": "pro_monthly", "flagged": True}, 422),
     ({"plan_level": "pro_monthly", "flagged_as": ("self-harm",)}, 422),
     ({"plan_level": "pro_monthly", "moderation_fails": True}, 503)],
    ids=["free-spent", "topic-refused", "topic-needs-care", "moderation-down"],
)
def test_a_plantao_that_does_not_open_leaves_no_row(client, auth_headers, mock_transport, account, status):
    rows = []
    mock_transport(_with_table(rows, _session_backend(**account)))
    assert _start(client, auth_headers).status_code == status
    assert rows == []


def test_a_plantao_whose_voice_session_fails_leaves_no_row(client, auth_headers, mock_transport):
    rows = []
    inner = _session_backend(plan_level="pro_monthly")

    def handler(request):
        if "client_secrets" in request.url.path:
            return httpx.Response(400, json={"error": {"message": "no"}})
        return inner(request)

    mock_transport(_with_table(rows, handler))
    assert _start(client, auth_headers).status_code == 502
    assert rows == []


def test_the_trace_failing_never_costs_the_learner_the_plantao(client, auth_headers, mock_transport, caplog):
    caplog.set_level("INFO")
    calls = []
    mock_transport(_with_table([], _session_backend(plan_level="pro_monthly", calls=calls), fails=True))
    res = _start(client, auth_headers)
    assert res.status_code == 200
    assert res.json()["clientSecret"] == "ek_live_abc"
    assert "plantao: session not traced" in caplog.text
    assert "Viagem para Lisboa" not in caplog.text


@pytest.mark.parametrize(("seconds", "kept"), [(1.9, True), (2.1, False)])
def test_a_slow_trace_write_is_given_up_after_two_seconds(
    client, auth_headers, mock_transport, monkeypatch, caplog, seconds, kept,
):
    # Review of 2026-12-11: the trace fails open, so a slow Supabase must not hold the session (the app gives up on
    # it after 15 s, and moderation, Google and OpenAI come first).
    caplog.set_level("INFO")
    rows = []
    mock_transport(_with_slow_table(rows, _session_backend(plan_level="pro_monthly"), seconds, monkeypatch))
    res = _start(client, auth_headers)
    assert res.status_code == 200
    assert res.json()["clientSecret"] == "ek_live_abc"
    assert rows == ([_row()] if kept else [])
    assert ("plantao: session not traced (TimeoutError)" in caplog.text) is (not kept)


# ── The beats count the seconds in it ─────────────────────────────────────────


def _beat_rows(**patch):
    return [_row(session_id=SESSION, **patch)]


def _parsed(moment: str) -> datetime:
    parsed = datetime.fromisoformat(moment)
    assert parsed.tzinfo is not None
    return parsed


def test_the_beats_put_the_plantaos_seconds_and_last_beat_in_its_row(client, auth_headers, mock_transport):
    rows = _beat_rows()
    mock_transport(_with_table(rows, _time_backend({}, plan_level="pro")))
    before = datetime.now(UTC)
    _beat(client, auth_headers, "b1")
    _beat(client, auth_headers, "b2", delta=20)
    after = datetime.now(UTC)
    assert rows[0]["seconds_used"] == 35
    assert before <= _parsed(rows[0]["last_heartbeat_at"]) <= after
    assert {k: v for k, v in rows[0].items() if k not in ("seconds_used", "last_heartbeat_at")} == {
        k: v for k, v in _beat_rows()[0].items() if k not in ("seconds_used", "last_heartbeat_at")
    }


def test_the_zero_second_read_before_the_voice_opens_is_not_a_beat(client, auth_headers, mock_transport):
    # Review of 2026-12-11: the app reads its budget with a 0 s beat before the voice session opens. Counted as a
    # beat, a Plantão whose connection dropped at once would look like one that talked (query 6 of the doc).
    rows = _beat_rows()
    mock_transport(_with_table(rows, _time_backend({}, plan_level="pro")))
    assert _beat(client, auth_headers, "status", delta=0).status_code == 200
    assert rows == _beat_rows()
    _beat(client, auth_headers, "b1")
    assert rows[0]["seconds_used"] == 15 and rows[0]["last_heartbeat_at"] is not None


def test_a_resent_beat_does_not_add_its_seconds_twice(client, auth_headers, mock_transport):
    rows = _beat_rows()
    mock_transport(_with_table(rows, _time_backend({}, plan_level="pro")))
    _beat(client, auth_headers, "b1")
    _beat(client, auth_headers, "b1")
    assert rows[0]["seconds_used"] == 15


def test_an_admins_beats_count_in_the_row_too(client, auth_headers, mock_transport):
    rows = _beat_rows()
    state = {"rows": {f"plantao:{SESSION}": {"consumed": 600, "last": "b40"}}}
    mock_transport(_with_table(rows, _time_backend(state, role="admin")))
    _beat(client, auth_headers, "b41", delta=30)
    assert rows[0]["seconds_used"] == 630


def test_a_beat_refused_for_an_unreadable_budget_leaves_the_row_as_it_was(client, auth_headers, mock_transport):
    rows = _beat_rows(seconds_used=30, last_heartbeat_at="2026-12-11T13:00:30+00:00")
    mock_transport(_with_table(rows, _time_backend({}, stripe_fails=True, free_consumed=300)))
    assert _beat(client, auth_headers, "b3").status_code == 503
    assert rows == _beat_rows(seconds_used=30, last_heartbeat_at="2026-12-11T13:00:30+00:00")


def test_a_beat_never_writes_another_accounts_row(client, auth_headers, mock_transport):
    theirs = _row(user_id=OTHER_USER, session_id=SESSION, seconds_used=300)
    rows = [dict(theirs)]
    mock_transport(_with_table(rows, _time_backend({}, plan_level="pro")))
    assert _beat(client, auth_headers, "b1").status_code == 200
    assert rows == [theirs]


@pytest.mark.parametrize(("seconds", "kept"), [(1.9, True), (2.1, False)])
def test_a_slow_beat_trace_is_given_up_after_two_seconds(
    client, auth_headers, mock_transport, monkeypatch, caplog, seconds, kept,
):
    caplog.set_level("INFO")
    rows, state = _beat_rows(), {}
    mock_transport(_with_slow_table(rows, _time_backend(state, plan_level="pro"), seconds, monkeypatch))
    res = _beat(client, auth_headers, "b1")
    assert res.status_code == 200
    assert res.json()["consumedSeconds"] == 15
    assert state["pool_added"] == [15]
    assert rows[0]["seconds_used"] == (15 if kept else 0)
    assert ("plantao: beat not traced (TimeoutError)" in caplog.text) is (not kept)


def test_the_trace_failing_never_fails_the_beat(client, auth_headers, mock_transport, caplog):
    caplog.set_level("INFO")
    state = {}
    mock_transport(_with_table([], _time_backend(state, plan_level="pro"), fails=True))
    res = _beat(client, auth_headers, "b1")
    assert res.status_code == 200
    assert res.json()["consumedSeconds"] == 15
    assert state["pool_added"] == [15]
    assert "plantao: beat not traced" in caplog.text
