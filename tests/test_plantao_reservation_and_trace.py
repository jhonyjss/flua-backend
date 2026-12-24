"""Where the two Plantão specs of 2026-12-11 meet when a session opens (flueai-app docs/specs/):
2026-12-11-seguranca-voz-e-contas reserves and spends a free account's minutes when its Plantão opens, and
2026-12-11-plantao-memoria-rastreio-limites writes the Plantão's row in plantao_sessions. Both act on the same
POST /api/realtime/session (mode "plantao"): a session that opens has both; one that is refused, or that loses its
free minutes, has neither; a Retomada or the reserve on OpenAI reserves nothing more and only updates the row.
Admins read no person registry and keep a summary without seconds spent. Supabase, OpenAI and Google are faked at
the HTTP boundary."""
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.core import clock
from app.core.config import get_settings
from tests.test_free_by_person import _as, _key
from tests.test_plantao import (
    SESSION_ID,
    SUMMARY,
    USER_ID,
    _notes,
    _session_backend,
    _summary_backend,
    _summary_body,
)
from tests.test_plantao_gemini import GEMINI_KEY
from tests.test_plantao_gemini import _backend as _gemini_backend
from tests.test_plantao_tracking import _row, _start, _with_table

NOW = datetime(2026, 12, 11, 15, 0, 0, tzinfo=UTC)
RESERVE_RPC = "/rpc/reserve_plantao_free_seconds"
# The free account of these tests has spent 210 of its 300 free seconds: its Plantão reserves the 90 left.
RESERVED = {SESSION_ID: {"seconds": 90, "reserved_at": NOW.isoformat()}}


@pytest.fixture()
def at(monkeypatch):
    """Moves the backend's clock (and the fake reservation's) to NOW + `seconds`."""

    def move(seconds: float = 0) -> None:
        monkeypatch.setattr(clock, "now", lambda: NOW + timedelta(seconds=seconds))

    move()
    return move


@pytest.fixture()
def gemini_on(monkeypatch):
    """Gemini for the test account (the list), with a key."""
    monkeypatch.setenv("GEMINI_API_KEY", GEMINI_KEY)
    monkeypatch.setenv("GEMINI_LIVE_USER_IDS", USER_ID)
    monkeypatch.delenv("GEMINI_PLANTAO_ALL", raising=False)
    get_settings.cache_clear()


def _counting(inner, hits: list, fragment: str):
    """`inner`, recording every request whose path contains `fragment`."""

    def handler(request: httpx.Request) -> httpx.Response:
        if fragment in request.url.path:
            hits.append(request)
        return inner(request)

    return handler


def _free_left(client, headers) -> int:
    return client.get("/api/plantao/context", headers=headers).json()["freeSecondsRemaining"]


# ── A free Plantão that opens: its reservation and its row ────────────────────


def test_a_free_plantao_reserves_its_minutes_and_leaves_its_row(client, auth_headers, mock_transport, at):
    rows, held = [], {}
    mock_transport(_with_table(rows, _session_backend(free_consumed=210, reservations=held)))
    assert _start(client, auth_headers).status_code == 200
    assert held == RESERVED
    assert rows == [_row()]
    assert _free_left(client, auth_headers) == 0


def test_a_free_retomada_on_another_provider_reserves_nothing_more_and_only_updates_the_row(
    client, auth_headers, mock_transport, at, gemini_on,
):
    rows, held, calls, reserves = [], {}, [], []
    backend = _gemini_backend(calls, plan_level=None, free_consumed=210, reservations=held)
    mock_transport(_with_table(rows, _counting(backend, reserves, RESERVE_RPC)))
    first = _start(client, auth_headers, providers=["openai", "gemini"])
    assert first.json()["provider"] == "gemini"
    assert rows == [_row(provider="gemini", model="gemini-4-live")]
    at(60)  # 30 of the 90 reserved seconds are left
    again = _start(client, auth_headers, providers=["openai"])
    assert again.status_code == 200
    assert again.json()["provider"] == "openai"
    assert len(reserves) == 1
    assert held == RESERVED
    assert rows == [_row()]  # same start, provider and model of the Retomada


def test_a_free_plantao_whose_gemini_fails_reserves_once_and_is_traced_as_openai(
    client, auth_headers, mock_transport, at, gemini_on,
):
    rows, held, calls, reserves = [], {}, [], []
    google_down = lambda request: httpx.Response(500, json={"error": {"message": "down"}})  # noqa: E731
    backend = _gemini_backend(calls, google=google_down, plan_level=None, free_consumed=210, reservations=held)
    mock_transport(_with_table(rows, _counting(backend, reserves, RESERVE_RPC)))
    res = _start(client, auth_headers, providers=["openai", "gemini"])
    assert res.status_code == 200
    assert res.json()["provider"] == "openai"
    assert len(reserves) == 1
    assert held == RESERVED
    assert rows == [_row(fallback_reason="upstream")]  # Google's 500 (ADR 0005)


# ── A free Plantão that does not open: no reservation and no row ──────────────


@pytest.mark.parametrize(
    ("account", "status", "code"),
    [({"flagged_as": ("self-harm/intent",)}, 422, "topic_needs_care"),
     ({"flagged": True}, 422, "topic_refused"),
     ({"moderation_fails": True}, 503, "plantao_unavailable")],
    ids=["topic-needs-care", "topic-refused", "moderation-down"],
)
def test_a_refused_topic_of_a_free_account_reserves_nothing_and_leaves_no_row(
    client, auth_headers, mock_transport, at, account, status, code,
):
    rows, held, reserves = [], {}, []
    backend = _session_backend(free_consumed=210, reservations=held, **account)
    mock_transport(_with_table(rows, _counting(backend, reserves, RESERVE_RPC)))
    res = _start(client, auth_headers, topic="quero sumir")
    assert res.status_code == status
    assert res.json()["detail"]["code"] == code
    assert reserves == []
    assert held == {}
    assert rows == []
    assert _free_left(client, auth_headers) == 90


def test_another_account_of_a_person_without_free_minutes_leaves_no_row(client, mock_transport, at):
    rows, held, reserves = [], {}, []
    people = {_key("ana@gmail.com"): {"seconds": 300, "lessons": []}}
    backend = _session_backend(people=people, reservations=held)
    mock_transport(_with_table(rows, _counting(backend, reserves, RESERVE_RPC)))
    res = _start(client, _as("a.na+plantao@gmail.com"))
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "plantao_free_minutes_exhausted"
    assert reserves == []
    assert rows == []


def test_free_minutes_lost_to_another_session_meanwhile_leave_no_row(client, auth_headers, mock_transport, at):
    # Read 90 s left, but another session of the account reserved them before this one wrote: the minted secret is
    # never handed out, so this Plantão never opened.
    rows, held = [], {}
    mock_transport(_with_table(rows, _session_backend(free_consumed=210, reservations=held, rival_takes=90)))
    res = _start(client, auth_headers)
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "plantao_free_minutes_exhausted"
    assert rows == []


def test_a_reservation_that_cannot_be_kept_leaves_no_row(client, auth_headers, mock_transport, at):
    rows = []
    rest = _session_backend(free_consumed=210, reservations={})

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(RESERVE_RPC):
            return httpx.Response(500, json={"message": "down"})
        return rest(request)

    mock_transport(_with_table(rows, handler))
    res = _start(client, auth_headers)
    assert res.status_code == 503
    assert res.json()["detail"]["code"] == "plantao_unavailable"
    assert rows == []


# ── Admins: no person registry, a row, and a summary without seconds ──────────


def test_an_admin_without_a_person_key_opens_a_traced_plantao_and_keeps_its_summary(
    client, auth_headers, mock_transport, monkeypatch, at,
):
    # Without PERK_IDENTITY_SECRET the free perks fail closed; an admin never reads them (spec seguranca, A3), and its
    # summary needs no seconds spent (spec memória, story 3).
    monkeypatch.setenv("PERK_IDENTITY_SECRET", "")
    get_settings.cache_clear()
    rows, store, held, registry, reserves = [], [], {}, [], []
    backend = _summary_backend(store, played={}, role="admin", free_consumed=2100, reservations=held)
    backend = _counting(_counting(backend, registry, "free_perks_by_person"), reserves, RESERVE_RPC)
    mock_transport(_with_table(rows, backend))
    assert _start(client, auth_headers).status_code == 200
    assert rows == [_row()]
    res = client.post("/api/plantao/summaries", json=_summary_body(sessionId=SESSION_ID), headers=auth_headers)
    assert res.status_code == 200
    assert res.json() == SUMMARY
    assert [(r["session_id"], _notes(r)) for r in store] == [(SESSION_ID, SUMMARY)]
    assert registry == []
    assert reserves == []
    assert held == {}
