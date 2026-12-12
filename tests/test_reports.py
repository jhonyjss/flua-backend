"""POST /api/reports — "Denunciar resposta" from inside the app (flueai-app
docs/specs/2026-12-12-plantao-reserva-e-denuncia.md, ticket 03; ADR 0005). One row per report in flua_reports
(flueai migration 20261212_plantao_fallback_and_reports.sql), written by the service role; 10 per account per
rolling hour, counted from the table. Seam: the route. Supabase is faked at the HTTP boundary."""
import json
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.core import clock
from tests.conftest import make_token

USER = "00000000-0000-0000-0000-000000000001"
OTHER = "00000000-0000-0000-0000-000000000002"
SESSION = "6f1c2a52-4c55-4a3e-9d7e-0d3f6b1f9a10"
NOW = datetime(2026, 12, 12, 15, 0, tzinfo=UTC)
NOTE = "Ela disse uma coisa feia sobre mim."
LINE = "Great! Now tell me about Lisbon."


@pytest.fixture(autouse=True)
def frozen(monkeypatch):
    monkeypatch.setattr(clock, "now", lambda: NOW)


def _table(rows: list[dict], calls: list, *, read_fails=False, write_fails=False, missing=False, unreachable=None):
    """flua_reports as PostgREST serves it to the service role: a GET filtered by user_id=eq. and created_at=gte.
    (with select and limit), and a POST that inserts one row (id and created_at from the table's defaults, the
    optional columns empty) and returns it. Anything else: 404."""

    def handler(request: httpx.Request) -> httpx.Response:
        if not request.url.path.endswith("/rest/v1/flua_reports"):
            return httpx.Response(404, json={"message": "unexpected"})
        calls.append((request.method, request))
        assert request.headers["authorization"] == "Bearer service-key"
        if unreachable == request.method:
            raise httpx.ConnectError("supabase out of reach", request=request)
        if missing:  # the migration is not applied yet: PostgREST does not know the table
            return httpx.Response(404, json={"code": "PGRST205", "message": "Could not find the table"})
        if request.method == "GET":
            if read_fails:
                return httpx.Response(500, json={"message": "down"})
            params = request.url.params
            found = [r for r in rows if params.get("user_id") == f"eq.{r['user_id']}"]
            since = params.get("created_at", "")
            if since.startswith("gte."):
                found = [r for r in found
                         if datetime.fromisoformat(r["created_at"]) >= datetime.fromisoformat(since[4:])]
            if "limit" in params:
                found = found[: int(params["limit"])]
            return httpx.Response(200, json=[{"id": r["id"]} for r in found])
        if request.method == "POST":
            if write_fails:
                return httpx.Response(500, json={"message": "down"})
            sent = json.loads(request.content)
            row = {"id": str(uuid.uuid4()), "created_at": NOW.isoformat(), "session_id": None, "detail": None,
                   "note": None, **sent}
            rows.append(row)
            return httpx.Response(201, json=[row])
        return httpx.Response(405)

    return handler


def _body(**patch):
    body = {"screen": "plantao", "sessionId": SESSION, "detail": "Viagem para Lisboa", "fluaLines": [LINE],
            "reason": "offensive", "note": NOTE}
    body.update(patch)
    return {k: v for k, v in body.items() if v is not ...}


def _send(client, body, user=USER):
    return client.post("/api/reports", json=body, headers={"Authorization": f"Bearer {make_token(user)}"})


def _earlier(user: str, minutes: float) -> dict:
    return {"id": str(uuid.uuid4()), "user_id": user, "created_at": (NOW - timedelta(minutes=minutes)).isoformat(),
            "screen": "aula", "flua_lines": [], "reason": "wrong"}


# ── The report is kept ────────────────────────────────────────────────────────


def test_a_report_is_kept_with_the_account_and_answers_its_id(client, mock_transport):
    rows, calls = [], []
    mock_transport(_table(rows, calls))
    res = _send(client, _body())
    assert res.status_code == 201
    assert len(rows) == 1
    assert res.json() == {"id": rows[0]["id"]}
    assert rows[0] == {
        "id": rows[0]["id"], "created_at": NOW.isoformat(), "user_id": USER, "screen": "plantao",
        "session_id": SESSION, "detail": "Viagem para Lisboa", "flua_lines": [LINE], "reason": "offensive",
        "note": NOTE,
    }


def test_a_report_from_a_lesson_without_session_detail_or_note(client, mock_transport):
    rows, calls = [], []
    mock_transport(_table(rows, calls))
    res = _send(client, _body(screen="aula", sessionId=..., detail=..., note=..., fluaLines=[], reason="other"))
    assert res.status_code == 201
    assert rows == [{"id": res.json()["id"], "created_at": NOW.isoformat(), "user_id": USER, "screen": "aula",
                     "session_id": None, "detail": None, "flua_lines": [], "reason": "other", "note": None}]


def test_blank_detail_and_note_are_kept_empty_and_text_is_trimmed(client, mock_transport):
    rows, calls = [], []
    mock_transport(_table(rows, calls))
    res = _send(client, _body(detail="   ", note="  \n ", fluaLines=[f"  {LINE}  "]))
    assert res.status_code == 201
    assert (rows[0]["detail"], rows[0]["note"], rows[0]["flua_lines"]) == (None, None, [LINE])


@pytest.mark.parametrize("reason", ["offensive", "wrong", "inappropriate", "other"])
def test_each_reason_of_the_contract_is_kept(client, mock_transport, reason):
    rows, calls = [], []
    mock_transport(_table(rows, calls))
    assert _send(client, _body(reason=reason)).status_code == 201
    assert rows[0]["reason"] == reason


def test_the_limits_themselves_are_accepted(client, mock_transport):
    rows, calls = [], []
    mock_transport(_table(rows, calls))
    res = _send(client, _body(detail="d" * 120, note="n" * 1000, fluaLines=["x" * 400] * 5))
    assert res.status_code == 201
    assert (len(rows[0]["detail"]), len(rows[0]["note"]), rows[0]["flua_lines"]) == (120, 1000, ["x" * 400] * 5)


# ── Refused ───────────────────────────────────────────────────────────────────


def test_without_an_account_nothing_is_kept(client, mock_transport):
    rows, calls = [], []
    mock_transport(_table(rows, calls))
    res = client.post("/api/reports", json=_body())
    assert res.status_code == 401
    assert calls == []


OUTSIDE_THE_CONTRACT = {
    "unknown-reason": {"reason": "spam"},
    "unknown-screen": {"screen": "home"},
    "long-detail": {"detail": "d" * 121},
    "long-note": {"note": "n" * 1001},
    "six-lines": {"fluaLines": ["x"] * 6},
    "long-line": {"fluaLines": ["ok", "x" * 401]},
    "blank-line": {"fluaLines": ["ok", "   "]},
    "session-not-a-uuid": {"sessionId": "plantao-1"},
    # Postgres text has no NUL: the table would refuse it, and the learner would get 503 for a bad body.
    "nul-in-line": {"fluaLines": ["ok", "Great!\x00"]},
    "nul-in-detail": {"detail": "Viagem\x00"},
    "nul-in-note": {"note": "Ela disse\x00 isso"},
    "no-reason": {"reason": ...},
    "no-screen": {"screen": ...},
    "no-lines": {"fluaLines": ...},
}


@pytest.mark.parametrize("patch", OUTSIDE_THE_CONTRACT.values(), ids=OUTSIDE_THE_CONTRACT.keys())
def test_a_body_outside_the_contract_is_refused_and_nothing_is_kept(client, mock_transport, patch):
    rows, calls = [], []
    mock_transport(_table(rows, calls))
    assert _send(client, _body(**patch)).status_code == 422
    assert calls == []


# ── Ten per account per rolling hour ──────────────────────────────────────────


def _limit_body(res):
    return res.json()["detail"]["code"]


def test_the_eleventh_report_of_the_hour_is_refused(client, mock_transport):
    rows, calls = [], []
    mock_transport(_table(rows, calls))
    for _ in range(10):
        assert _send(client, _body()).status_code == 201
    res = _send(client, _body())
    assert res.status_code == 429
    assert _limit_body(res) == "report_limit"
    assert len(rows) == 10


def test_the_limit_is_read_from_the_table_not_from_this_machine(client, mock_transport):
    # Ten reports this hour, kept by another machine (or before a deploy): the first one here is the eleventh.
    rows = [_earlier(USER, minutes=59) for _ in range(10)]
    calls = []
    mock_transport(_table(rows, calls))
    res = _send(client, _body())
    assert res.status_code == 429
    assert len(rows) == 10
    count = next(req for method, req in calls if method == "GET")
    assert count.url.params["user_id"] == f"eq.{USER}"


def test_reports_older_than_an_hour_do_not_count(client, mock_transport):
    rows = [_earlier(USER, minutes=60.5)] + [_earlier(USER, minutes=59) for _ in range(9)]
    calls = []
    mock_transport(_table(rows, calls))
    assert _send(client, _body()).status_code == 201
    assert len(rows) == 11


def test_another_accounts_reports_do_not_count(client, mock_transport):
    rows = [_earlier(OTHER, minutes=1) for _ in range(10)]
    calls = []
    mock_transport(_table(rows, calls))
    assert _send(client, _body()).status_code == 201
    assert [r["user_id"] for r in rows].count(USER) == 1


# ── Supabase out of reach ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("table", "method"),
    [({"read_fails": True}, "GET"), ({"write_fails": True}, "POST"), ({"missing": True}, "GET"),
     ({"unreachable": "GET"}, "GET"), ({"unreachable": "POST"}, "POST")],
    ids=["count-fails", "insert-fails", "table-missing", "count-unreachable", "insert-unreachable"],
)
def test_a_report_that_cannot_be_kept_says_so_without_its_content_in_the_log(
    client, mock_transport, caplog, table, method,
):
    caplog.set_level("INFO")
    rows, calls = [], []
    mock_transport(_table(rows, calls, **table))
    res = _send(client, _body())
    assert res.status_code == 503
    assert res.json()["detail"]["code"] == "report_unavailable"
    assert method in [m for m, _ in calls]  # Supabase was reached and failed as staged
    assert rows == []
    assert NOTE not in caplog.text and LINE not in caplog.text


def test_a_kept_report_is_logged_without_its_content(client, mock_transport, caplog):
    caplog.set_level("INFO")
    rows, calls = [], []
    mock_transport(_table(rows, calls))
    assert _send(client, _body()).status_code == 201
    assert f"flua_report_saved id={rows[0]['id']} screen=plantao reason=offensive" in caplog.text
    assert NOTE not in caplog.text and LINE not in caplog.text and "Viagem para Lisboa" not in caplog.text
