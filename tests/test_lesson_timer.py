"""Server-enforced per-lesson time budget: 10 min for everyone, plus the month's pool for subscribers."""
import json
import logging

import httpx
import pytest

from app.services import lesson_timer


def _free_subscription_handler(extra=None):
    """Build a MockTransport handler. `extra` lets a test inject lesson_time_usage
    behaviour; by default the user is free (no subscription row)."""
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if "stripe_subscriptions" in path:
            return httpx.Response(200, json=[])  # free → 10 min
        if extra is not None and "lesson_time_usage" in path:
            return extra(request)
        if "lesson_time_usage" in path:
            return httpx.Response(200, json=[])  # no usage yet
        return httpx.Response(200, json=[])
    return handler


def test_free_plan_gets_ten_minute_budget(client, auth_headers, mock_transport):
    mock_transport(_free_subscription_handler())
    res = client.get("/api/users/me/lessons/beginner-01/time", headers=auth_headers)
    assert res.status_code == 200
    data = res.json()
    assert data["limitSeconds"] == 600
    assert data["remainingSeconds"] == 600
    assert data["expired"] is False


def test_paid_plan_gets_ten_minutes_and_the_month(client, auth_headers, mock_transport):
    def handler(request: httpx.Request) -> httpx.Response:
        if "stripe_subscriptions" in request.url.path:
            return httpx.Response(200, json=[{"status": "active", "plan_level": "pro"}])
        return httpx.Response(200, json=[])

    mock_transport(handler)
    res = client.get("/api/users/me/lessons/beginner-01/time", headers=auth_headers)
    assert res.status_code == 200
    assert res.json() == {
        "limitSeconds": 600, "consumedSeconds": 0, "remainingSeconds": 600, "expired": False,
        "isUnlimited": False, "monthlyLimitSeconds": 7200, "monthlyRemainingSeconds": 7200, "expiredReason": None,
    }


def test_heartbeat_accumulates_clamps_and_expires(client, auth_headers, mock_transport):
    state = {"consumed": 0, "exists": False}

    def usage(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            rows = [{"id": "row1", "consumed_seconds": state["consumed"]}] if state["exists"] else []
            return httpx.Response(200, json=rows)
        body = json.loads(request.content or b"{}")
        state["consumed"] = int(body.get("consumed_seconds", state["consumed"]))
        state["exists"] = True
        return httpx.Response(201 if request.method == "POST" else 200, json=[{"id": "row1"}])

    mock_transport(_free_subscription_handler(usage))

    # A forged 200s delta is clamped to the 90s max.
    r1 = client.post("/api/users/me/lessons/L1/time/heartbeat", json={"deltaSeconds": 200}, headers=auth_headers)
    assert r1.json()["consumedSeconds"] == 90
    assert r1.json()["expired"] is False

    # Accumulates across heartbeats until the 10-min (600s) free budget is spent.
    for _ in range(6):
        r = client.post("/api/users/me/lessons/L1/time/heartbeat", json={"deltaSeconds": 90}, headers=auth_headers)
    assert state["consumed"] >= 600
    assert r.json()["expired"] is True
    assert r.json()["remainingSeconds"] == 0


def test_time_endpoints_require_auth(client):
    assert client.get("/api/users/me/lessons/L1/time").status_code in (401, 403)
    assert client.post("/api/users/me/lessons/L1/time/heartbeat", json={"deltaSeconds": 10}).status_code in (401, 403)


def test_status_fails_open_when_usage_table_unreadable(client, auth_headers, mock_transport):
    def usage(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="relation does not exist")

    mock_transport(_free_subscription_handler(usage))
    res = client.get("/api/users/me/lessons/L1/time", headers=auth_headers)
    # Infra error must not lock the student out — permissive status returned.
    assert res.status_code == 200
    assert res.json()["expired"] is False


def test_admin_lesson_time_is_unlimited(client, auth_headers, mock_transport):
    # Server-side twin of the session mint, which lets admins past the lesson budget: the app's
    # countdown must not end an admin's lesson either.
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if "profiles" in path:
            return httpx.Response(200, json=[{"id": "u", "role": "admin"}])
        if "lesson_time_usage" in path:
            return httpx.Response(200, json=[{"id": "row-1", "consumed_seconds": 3600}])
        return httpx.Response(200, json=[])

    mock_transport(handler)
    status = client.get("/api/users/me/lessons/fund-u1-l2/time", headers=auth_headers).json()
    assert status["isUnlimited"] is True
    assert status["expired"] is False
    beat = client.post(
        "/api/users/me/lessons/fund-u1-l2/time/heartbeat", json={"deltaSeconds": 30}, headers=auth_headers,
    ).json()
    assert beat["isUnlimited"] is True
    assert beat["expired"] is False


def test_non_admin_status_says_limited(client, auth_headers, mock_transport):
    mock_transport(_free_subscription_handler())
    assert client.get("/api/users/me/lessons/beginner-01/time", headers=auth_headers).json()["isUnlimited"] is False


def _usage_store():
    """A one-row lesson_time_usage double that keeps what PATCH/POST write."""
    state = {"row": None, "writes": []}

    def usage(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=[state["row"]] if state["row"] else [])
        body = json.loads(request.content or b"{}")
        state["writes"].append((request.method, body))
        state["row"] = {**(state["row"] or {"id": "row1", "consumed_seconds": 0, "active_seconds": 0}), **body}
        return httpx.Response(201 if request.method == "POST" else 200, json=[state["row"]])

    return state, usage


def test_activity_records_time_without_spending_the_budget(client, auth_headers, mock_transport):
    state, usage = _usage_store()
    mock_transport(_free_subscription_handler(usage))

    first = client.post("/api/users/me/lessons/L1/activity", json={"deltaSeconds": 15}, headers=auth_headers)
    assert first.status_code == 200
    assert first.json() == {"activeSeconds": 15}
    # First beat creates the row with an untouched budget.
    method, body = state["writes"][0]
    assert method == "POST"
    assert body["consumed_seconds"] == 0
    assert body["active_seconds"] == 15
    assert body["limit_seconds"] == 600

    # A forged 200 s beat is clamped to 90, and later beats only move active_seconds.
    second = client.post("/api/users/me/lessons/L1/activity", json={"deltaSeconds": 200}, headers=auth_headers)
    assert second.json() == {"activeSeconds": 105}
    method, body = state["writes"][1]
    assert method == "PATCH"
    assert "consumed_seconds" not in body
    assert body["active_seconds"] == 105

    budget = client.get("/api/users/me/lessons/L1/time", headers=auth_headers).json()
    assert budget["consumedSeconds"] == 0
    assert budget["remainingSeconds"] == 600


def test_activity_storage_error_is_an_error_so_the_client_retries(client, auth_headers, mock_transport):
    def usage(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=[])
        return httpx.Response(400, json={"message": 'column "active_seconds" does not exist'})

    mock_transport(_free_subscription_handler(usage))
    res = client.post("/api/users/me/lessons/L1/activity", json={"deltaSeconds": 15}, headers=auth_headers)
    assert res.status_code == 503


def test_activity_requires_auth(client):
    assert client.post("/api/users/me/lessons/L1/activity", json={"deltaSeconds": 10}).status_code in (401, 403)


def _subscriber_usage_handler(state):
    """A Pro subscriber (so the month's pool applies) with one lesson_time_usage row in `state`;
    records every write to the lesson row and every seconds added to the month's pool."""
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if "stripe_subscriptions" in path:
            return httpx.Response(200, json=[{"status": "active", "plan_level": "pro"}])
        if "lesson_time_usage" in path:
            if request.method == "GET":
                rows = [state["row"]] if state["row"] else []
                return httpx.Response(200, json=rows)
            body = json.loads(request.content or b"{}")
            state["writes"].append(body)
            state["row"] = {**(state["row"] or {"id": "row1"}), **body}
            return httpx.Response(201 if request.method == "POST" else 200, json=[{"id": "row1"}])
        if path.endswith("/rpc/add_lesson_heartbeat"):
            return _lesson_heartbeat_fn(state, json.loads(request.content or b"{}"))
        if path.endswith("/rpc/add_voice_seconds"):
            body = json.loads(request.content or b"{}")
            state["pool_added"].append(body.get("p_delta"))
            return httpx.Response(200, json=sum(state["pool_added"]))
        return httpx.Response(200, json=[])
    return handler


def _lesson_heartbeat_fn(state, params):
    """public.add_lesson_heartbeat as PostgREST answers it (flueai migration 20261208): one statement that adds
    the beat unless the row's last_heartbeat_id is already this one. `state["heartbeat_fn"]` overrides it."""
    state.setdefault("heartbeat_calls", []).append(params)
    if state.get("heartbeat_fn") is not None:
        return state["heartbeat_fn"](params)
    row = state["row"]
    if row and row.get("last_heartbeat_id") == params["p_heartbeat_id"]:
        return httpx.Response(200, json={"consumed_seconds": row.get("consumed_seconds", 0), "counted": False})
    consumed = int((row or {}).get("consumed_seconds") or 0) + params["p_delta"]
    state["row"] = {**(row or {"id": "row1"}), "consumed_seconds": consumed,
                    "limit_seconds": params["p_limit"], "last_heartbeat_id": params["p_heartbeat_id"]}
    return httpx.Response(200, json={"consumed_seconds": consumed, "counted": True})


def test_resent_heartbeat_counts_once_in_the_lesson_and_the_month(client, auth_headers, mock_transport):
    state = {"row": None, "writes": [], "pool_added": []}
    mock_transport(_subscriber_usage_handler(state))
    beat = {"deltaSeconds": 15, "heartbeatId": "8b0f6a52-4a0e-4c49-9a7d-0d3f5d6c1e01"}

    first = client.post("/api/users/me/lessons/L1/time/heartbeat", json=beat, headers=auth_headers)
    again = client.post("/api/users/me/lessons/L1/time/heartbeat", json=beat, headers=auth_headers)

    assert first.json()["consumedSeconds"] == 15
    assert again.status_code == 200
    assert again.json()["consumedSeconds"] == 15
    assert state["pool_added"] == [15]
    assert state["row"]["last_heartbeat_id"] == "8b0f6a52-4a0e-4c49-9a7d-0d3f5d6c1e01"


def test_heartbeats_with_different_ids_both_count(client, auth_headers, mock_transport):
    state = {"row": None, "writes": [], "pool_added": []}
    mock_transport(_subscriber_usage_handler(state))

    client.post("/api/users/me/lessons/L1/time/heartbeat",
                json={"deltaSeconds": 15, "heartbeatId": "id-1"}, headers=auth_headers)
    second = client.post("/api/users/me/lessons/L1/time/heartbeat",
                         json={"deltaSeconds": 20, "heartbeatId": "id-2"}, headers=auth_headers)

    assert second.json()["consumedSeconds"] == 35
    assert state["pool_added"] == [15, 20]


def test_heartbeats_without_an_id_count_every_time(client, auth_headers, mock_transport):
    # The site and older app builds send no id: each beat counts, as before.
    state = {"row": None, "writes": [], "pool_added": []}
    mock_transport(_subscriber_usage_handler(state))

    client.post("/api/users/me/lessons/L1/time/heartbeat", json={"deltaSeconds": 15}, headers=auth_headers)
    second = client.post("/api/users/me/lessons/L1/time/heartbeat", json={"deltaSeconds": 15}, headers=auth_headers)

    assert second.json()["consumedSeconds"] == 30
    assert state["pool_added"] == [15, 15]
    assert all("last_heartbeat_id" not in write for write in state["writes"])


def test_heartbeat_id_longer_than_64_chars_is_refused(client, auth_headers, mock_transport):
    state = {"row": None, "writes": [], "pool_added": []}
    mock_transport(_subscriber_usage_handler(state))

    res = client.post("/api/users/me/lessons/L1/time/heartbeat",
                      json={"deltaSeconds": 15, "heartbeatId": "x" * 65}, headers=auth_headers)

    assert res.status_code == 422
    assert state["writes"] == []


def test_heartbeat_with_an_id_is_one_atomic_call_to_the_database(client, auth_headers, mock_transport):
    # Read-compare-write let two concurrent beats with one id both count; the function adds or skips in one
    # statement, so the lesson row is never written by hand for a beat with an id.
    state = {"row": None, "writes": [], "pool_added": []}
    mock_transport(_subscriber_usage_handler(state))

    res = client.post("/api/users/me/lessons/L1/time/heartbeat",
                      json={"deltaSeconds": 15, "heartbeatId": "beat-1"}, headers=auth_headers)

    assert res.json()["consumedSeconds"] == 15
    assert state["heartbeat_calls"] == [{
        "p_user_id": "00000000-0000-0000-0000-000000000001", "p_lesson_id": "L1",
        "p_delta": 15, "p_heartbeat_id": "beat-1", "p_limit": 600,
    }]
    assert state["writes"] == []


def test_beat_a_concurrent_twin_already_counted_spends_nothing(client, auth_headers, mock_transport):
    # The row read here does not show the id yet (the twin beat commits in between): only the function's
    # answer says whether this beat counted.
    state = {"row": {"id": "row1", "consumed_seconds": 30}, "writes": [], "pool_added": []}
    state["heartbeat_fn"] = lambda params: httpx.Response(200, json={"consumed_seconds": 45, "counted": False})
    mock_transport(_subscriber_usage_handler(state))

    res = client.post("/api/users/me/lessons/L1/time/heartbeat",
                      json={"deltaSeconds": 15, "heartbeatId": "beat-1"}, headers=auth_headers)

    assert res.status_code == 200
    assert res.json()["consumedSeconds"] == 45
    assert state["pool_added"] == []
    assert state["writes"] == []


def test_heartbeat_id_with_uppercase_letters_is_opaque(client, auth_headers, mock_transport):
    state = {"row": None, "writes": [], "pool_added": []}
    mock_transport(_subscriber_usage_handler(state))
    beat = {"deltaSeconds": 15, "heartbeatId": "8B0F6A52-4A0E-4C49-9A7D-0D3F5D6C1E01"}

    first = client.post("/api/users/me/lessons/L1/time/heartbeat", json=beat, headers=auth_headers)
    again = client.post("/api/users/me/lessons/L1/time/heartbeat", json=beat, headers=auth_headers)

    assert first.status_code == 200
    assert again.json()["consumedSeconds"] == 15
    assert state["pool_added"] == [15]
    assert [call["p_heartbeat_id"] for call in state["heartbeat_calls"]] == [
        "8B0F6A52-4A0E-4C49-9A7D-0D3F5D6C1E01", "8B0F6A52-4A0E-4C49-9A7D-0D3F5D6C1E01",
    ]


@pytest.mark.parametrize(("status", "code"), [(404, "PGRST202"), (400, "PGRST204")], ids=["no-function", "no-column"])
def test_before_the_migration_a_beat_with_an_id_still_counts(
    client, auth_headers, mock_transport, monkeypatch, caplog, status, code,
):
    # A backend deployed before the flueai migration: PostgREST knows no add_lesson_heartbeat (or no
    # last_heartbeat_id). Lesson time keeps counting by the old path, without the id, and one warning says why.
    monkeypatch.setattr(lesson_timer, "_warned_missing_fn", False)
    state = {"row": None, "writes": [], "pool_added": []}
    state["heartbeat_fn"] = lambda params: httpx.Response(status, json={
        "code": code, "details": None, "hint": None, "message": "Could not find it in the schema cache",
    })
    mock_transport(_subscriber_usage_handler(state))

    with caplog.at_level(logging.WARNING, logger="app.services.lesson_timer"):
        first = client.post("/api/users/me/lessons/L1/time/heartbeat",
                            json={"deltaSeconds": 15, "heartbeatId": "beat-1"}, headers=auth_headers)
        second = client.post("/api/users/me/lessons/L1/time/heartbeat",
                             json={"deltaSeconds": 20, "heartbeatId": "beat-2"}, headers=auth_headers)

    assert first.status_code == 200
    assert second.json()["consumedSeconds"] == 35
    assert state["pool_added"] == [15, 20]
    assert all("last_heartbeat_id" not in write for write in state["writes"])
    assert len([r for r in caplog.records if "add_lesson_heartbeat missing" in r.getMessage()]) == 1


def test_other_database_error_on_a_beat_with_an_id_fails_open(client, auth_headers, mock_transport):
    # Not a missing migration: the stored time comes back as it is, nothing is written by hand (a beat the
    # function may have counted must not be added twice), and the lesson goes on.
    state = {"row": {"id": "row1", "consumed_seconds": 30}, "writes": [], "pool_added": []}
    state["heartbeat_fn"] = lambda params: httpx.Response(500, json={"code": "XX000", "message": "boom"})
    mock_transport(_subscriber_usage_handler(state))

    res = client.post("/api/users/me/lessons/L1/time/heartbeat",
                      json={"deltaSeconds": 15, "heartbeatId": "beat-1"}, headers=auth_headers)

    assert res.status_code == 200
    assert res.json()["consumedSeconds"] == 30
    assert state["writes"] == []
