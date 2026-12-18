"""Read-only, per-account history and recovery backed by synthetic Supabase and model responses."""
import asyncio
import json
from collections import OrderedDict
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.core import clock
from app.schemas.plantao import PlantaoSummaryRequest
from app.services import plantao
from tests.test_plantao import OTHER_USER, SESSION, SUMMARY, USER_ID, _row, _summary_backend, _summary_body
from tests.test_plantao_assessment import CARD, TURNS, _request

PATH = "/api/plantao/history"
COUNTS = {"grammar": 1, "vocabulary": 0, "expression": 0}
PROGRESS = {"version": 1, "seconds": 60, "learnerTurns": 2, "correctionMode": "teacher", "counts": COUNTS}
NOW = datetime(2026, 12, 31, 10, 0, 1, tzinfo=UTC)


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(clock, "now", lambda: NOW)
    monkeypatch.setattr(plantao, "_pending_counts", OrderedDict())


def _history(client, auth_headers):
    response = client.get(PATH, headers=auth_headers)
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    return response.json()["items"]


def _backend(mock_transport, store, *, card=CARD, played=None, role="student", patch_error=False):
    calls, patches = [], []
    other = _summary_backend(store, calls=calls, model_says={**SUMMARY, "assessment": card},
                             played=played, role=role, plan_level="pro_monthly")

    def handler(request):
        if request.method != "PATCH":
            return other(request)
        assert request.url.path.endswith("/plantao_summaries")
        params = request.url.params
        assert params["user_id"] == f"eq.{USER_ID}" and params["session_id"] == f"eq.{SESSION}"
        assert params["summary->progress->>counts"] == "is.null"
        assert params["summary->progress->>version"] == "eq.1"
        values = json.loads(request.content)
        patches.append(values)
        if patch_error:
            return httpx.Response(503)
        for row in store:
            if (row["user_id"] == USER_ID and row["session_id"] == SESSION
                    and row["summary"]["progress"]["counts"] is None):
                row.update(values)
                return httpx.Response(200, json=[row])
        return httpx.Response(200, json=[])

    mock_transport(handler)
    return calls, patches


def test_history_is_private_read_only_newest_first_and_limited(client, auth_headers, mock_transport):
    store = [_row(i) for i in range(1, 32)] + [_row(31, user_id=OTHER_USER, topic="Private")]
    calls, patches = _backend(mock_transport, store)
    assert client.get(PATH).status_code == 401
    rows = _history(client, auth_headers)
    assert [row["topic"] for row in rows] == [f"Assunto {i}" for i in range(31, 1, -1)]
    assert rows[0] == {
        "sessionId": store[30]["session_id"], "createdAt": "2026-12-31T10:00:00Z",
        "targetLanguage": "en", "topic": "Assunto 31", "level": "basic", "language": "en", "reached": "Parou no ponto 31.",
        "correctionMode": None, "seconds": None, "learnerTurns": None, "counts": None,
        "nextTopics": ["Próximo 31"], "recurringErrors": ["Erro 31"],
    }
    assert not patches and not calls


def test_empty_history_and_unavailable_database_are_distinct(client, auth_headers, mock_transport, caplog):
    _backend(mock_transport, [])
    assert _history(client, auth_headers) == []
    mock_transport(lambda request: httpx.Response(503, text="do-not-log"))
    unavailable = client.get(PATH, headers=auth_headers)
    assert unavailable.status_code == 503 and "no-store" in unavailable.headers["cache-control"]
    assert "do-not-log" not in unavailable.text + caplog.text


def test_only_server_generated_aggregates_are_stored_and_never_sent_to_voice(client, auth_headers, mock_transport):
    store = []
    _backend(mock_transport, store)
    result = _request(client, auth_headers, correctionMode="teacher", seconds=999, counts=COUNTS, learnerTurns=40)
    assert "assessment" in result.json() and "progress" not in result.json()
    assert store[0]["summary"] == {**SUMMARY, "progress": PROGRESS}
    assert asyncio.run(plantao.memory(USER_ID))[0]["summary"] == SUMMARY
    history = _history(client, auth_headers)
    assert len(history) == 1
    assert {**{k: history[0][k] for k in PROGRESS if k != "version"}, "version": 1} == PROGRESS
    for key in ("assessment", "audioToken", "said", "natural", "exercise", "pendingQuestion", "progress"):
        assert key not in history[0]
    assert TURNS[0]["text"] not in json.dumps(history)


@pytest.mark.parametrize(("card", "counts"), [
    (None, None),
    ({**CARD, "corrections": []}, {"grammar": 0, "vocabulary": 0, "expression": 0}),
    ({**CARD, "corrections": [{"category": "grammar"}]}, None),
])
def test_admin_without_seconds_and_unavailable_or_empty_assessment(
    client, auth_headers, mock_transport, card, counts,
):
    store = []
    _backend(mock_transport, store, card=card, role="admin", played={})
    _request(client, auth_headers, turns=[TURNS[2], TURNS[2]])
    row = _history(client, auth_headers)[0]
    assert row["counts"] == counts
    assert row["seconds"] is None and row["correctionMode"] is None and row["learnerTurns"] == 2


def test_malformed_or_unknown_metrics_are_not_reported_as_zero(client, auth_headers, mock_transport):
    broken = {**PROGRESS, "learnerTurns": -1, "seconds": True, "counts": {**COUNTS, "expression": 3},
              "correctionMode": "arbitrary"}
    _backend(mock_transport, [
        _row(1, summary={**SUMMARY, "progress": broken, "assessment": CARD}),
        _row(2, summary={**SUMMARY, "progress": {**PROGRESS, "version": 2}}),
    ])
    for row in _history(client, auth_headers):
        assert all(row[key] is None for key in ("correctionMode", "counts", "seconds", "learnerTurns"))
        assert "assessment" not in row


def test_recovery_fills_counts_only_once_and_keeps_notes_and_account_boundaries(
    client, auth_headers, mock_transport,
):
    rival = _row(1, user_id=OTHER_USER) | {"session_id": SESSION}
    store = [rival.copy()]
    _, patches = _backend(mock_transport, store)
    _request(client, auth_headers, includeAssessment=False, correctionMode="teacher")
    assert _history(client, auth_headers)[0]["counts"] is None
    store[1]["summary"]["other"] = "future metadata"
    for _ in range(2):
        assert "assessment" in _request(client, auth_headers, correctionMode="teacher").json()
    assert len(patches) == 1 and store[0] == rival
    assert store[1]["summary"] == {**SUMMARY, "progress": PROGRESS, "other": "future metadata"}
    assert _history(client, auth_headers)[0]["counts"] == COUNTS


@pytest.mark.parametrize("change", ["different turns", "mode", "process restarted", "expired", "legacy"])
def test_unverified_recovery_never_changes_metrics(client, auth_headers, mock_transport, monkeypatch, change):
    store = []
    _, patches = _backend(mock_transport, store)
    _request(client, auth_headers, includeAssessment=False, correctionMode="teacher")
    args = {"correctionMode": "teacher"}
    if change == "different turns":
        args["turns"] = [*TURNS, {"speaker": "flua", "text": "Hello."}]
    elif change == "mode":
        args["correctionMode"] = "review"
    elif change == "process restarted":
        plantao._pending_counts.clear()
    elif change == "expired":
        monkeypatch.setattr(clock, "now", lambda: NOW + timedelta(minutes=31))
    else:
        store[0]["summary"].pop("progress")
    assert _request(client, auth_headers, **args).status_code == 200
    assert not patches and _history(client, auth_headers)[0]["counts"] is None


def test_failed_optional_backfill_preserves_practice(client, auth_headers, mock_transport):
    store = []
    _, patches = _backend(mock_transport, store, patch_error=True)
    _request(client, auth_headers, includeAssessment=False, correctionMode="teacher")
    assert "assessment" in _request(client, auth_headers, correctionMode="teacher").json()
    assert patches and _history(client, auth_headers)[0]["counts"] is None


@pytest.mark.asyncio
async def test_concurrent_recovery_keeps_one_observation(mock_transport):
    store = []
    _, patches = _backend(mock_transport, store)
    req = PlantaoSummaryRequest(**_summary_body(turns=TURNS, correctionMode="teacher"))
    await plantao.summarize(USER_ID, req)
    await asyncio.gather(*(
        plantao.summarize(USER_ID, req.model_copy(update={"includeAssessment": True})) for _ in range(2)
    ))
    assert len(patches) == len(store) == 1
    assert store[0]["summary"]["progress"] == PROGRESS


@pytest.mark.asyncio
async def test_two_unassessed_summaries_cannot_replace_the_winning_transcript_proof(mock_transport, monkeypatch):
    store = []
    calls, patches = _backend(mock_transport, store)
    winner = PlantaoSummaryRequest(**_summary_body(turns=TURNS, correctionMode="teacher"))
    rival = PlantaoSummaryRequest(**_summary_body(
        turns=[*TURNS, {"speaker": "flua", "text": "Another conversation."}], correctionMode="teacher",
    ))
    ask = plantao._ask_summary

    async def slow(*args, **kwargs):
        await asyncio.sleep(0)
        return await ask(*args, **kwargs)

    monkeypatch.setattr(plantao, "_ask_summary", slow)
    results = await asyncio.gather(plantao.summarize(USER_ID, winner), plantao.summarize(USER_ID, rival))
    assert results == [SUMMARY, SUMMARY]
    assert [kind for kind, _ in calls] == ["moderation", "summary"]
    await plantao.summarize(USER_ID, rival.model_copy(update={"includeAssessment": True}))
    assert not patches
    await plantao.summarize(USER_ID, winner.model_copy(update={"includeAssessment": True}))
    assert len(patches) == 1 and store[0]["summary"]["progress"]["counts"] == COUNTS


@pytest.mark.parametrize("response_body", [b"[]", b"", b"no proof", b"{}"])
def test_missing_insert_confirmation_never_authorizes_matching_summary(
    client, auth_headers, mock_transport, response_body,
):
    # Another process wins the race with the same projected summary and turn count.
    store = []
    backend = _summary_backend(store, model_says={**SUMMARY, "assessment": CARD}, plan_level="pro_monthly")

    def handler(request):
        if request.method == "PATCH":
            pytest.fail("unconfirmed writer cannot update a competing worker's counts")
        result = backend(request)
        if request.url.path.endswith("/plantao_summaries") and request.method == "POST":
            assert "resolution=ignore-duplicates" in request.headers["prefer"]
            assert "return=representation" in request.headers["prefer"]
            return httpx.Response(201, content=response_body)
        return result

    mock_transport(handler)
    assert _request(client, auth_headers, includeAssessment=False, correctionMode="teacher").json() == SUMMARY
    assert (USER_ID, SESSION) not in plantao._pending_counts
    assert "assessment" in _request(client, auth_headers, correctionMode="teacher").json()
    assert _history(client, auth_headers)[0]["counts"] is None


def test_recreated_row_does_not_inherit_a_prior_writers_proof(client, auth_headers, mock_transport):
    store = []
    _, patches = _backend(mock_transport, store)
    _request(client, auth_headers, includeAssessment=False, correctionMode="teacher")
    store[0]["created_at"] = NOW.isoformat()
    _request(client, auth_headers, correctionMode="teacher")
    assert not patches and _history(client, auth_headers)[0]["counts"] is None


def test_history_does_not_stringify_nested_data(client, auth_headers, mock_transport):
    sensitive = {"audioToken": "private"}
    _backend(mock_transport, [_row(1, summary={
        "reached": sensitive, "recurringErrors": [sensitive], "nextTopics": [sensitive, "Viagem"],
    })])
    row = _history(client, auth_headers)[0]
    assert row["reached"] == "" and row["recurringErrors"] == [] and row["nextTopics"] == ["Viagem"]
    assert "private" not in json.dumps(row)
