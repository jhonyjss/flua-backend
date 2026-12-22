"""A blocked account (flueai-app spec 2026-12-22-painel-do-dono, "Bloqueio"; stories 19, 21, 23).

Supabase is faked at HTTP. `profile` is the row the owner's panel edits.
"""
from datetime import timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
from starlette.websockets import WebSocketDisconnect

from app.core import clock
from app.services import plantao_calls
from tests.conftest import make_token
from tests.test_account import CUSTOMER, stripe_account  # noqa: F401 — one is a fixture
from tests.test_plantao import _beat, _time_backend
from tests.test_plantao_media import LIVE, enabled, google, sealed  # noqa: F401 — two are fixtures
from tests.test_plantao_wallet import HELD, TIME, kinds, setup, wallet  # noqa: F401 — `wallet` is a fixture

USER = "00000000-0000-0000-0000-000000000001"
SUSPENDED = {"code": "account_blocked", "message": "Conta suspensa. Fale com suporte@flueai.io"}


@pytest.fixture()
def profile() -> dict:
    return {"id": USER, "role": "user", "is_blocked": False, "is_active": True}


@pytest.fixture()
def transport(mock_transport, profile):
    """`mock_transport` whose block read answers from `profile`. `profile["status"]` makes that read fail."""

    def installer(handler):
        def answer(request: httpx.Request) -> httpx.Response:
            if request.url.params.get("select") != "is_blocked,is_active":
                return handler(request)
            assert request.url.params["id"] == f"eq.{USER}"
            if "status" in profile:
                return httpx.Response(profile["status"], json={"message": "down"})
            return httpx.Response(200, json=[profile])

        return mock_transport(answer, block_reads=True)

    return installer


@pytest.fixture()
def supabase(transport):
    """Every table is empty. Returns the requests that were not the block read."""
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        return httpx.Response(200, json=[])

    transport(handler)
    return seen


@pytest.mark.parametrize(("method", "path", "body"), [
    ("GET", "/api/plantao/context", None),
    ("GET", "/api/users/me/guided-lesson/access?lessonId=fund-u1-l2", None),
    ("POST", "/api/users/me/lessons/fund-u1-l2/start", {}),
    ("POST", "/api/realtime/session", {}),
    ("POST", "/api/ai/assist", {}),
    ("POST", "/api/stripe/create-checkout-session", {"planName": "pro", "billing": "monthly"}),
])
def test_a_blocked_account_is_refused(client, auth_headers, supabase, profile, method, path, body):
    profile["is_blocked"] = True
    res = client.request(method, path, json=body, headers=auth_headers)
    assert (res.status_code, res.json()["detail"]) == (403, SUSPENDED)


def test_a_deactivated_account_is_refused_too(client, auth_headers, supabase, profile):
    profile["is_active"] = False
    assert client.get("/api/plantao/context", headers=auth_headers).status_code == 403


def test_a_blocked_account_can_delete_itself(client, auth_headers, supabase, profile):
    profile["is_blocked"] = True
    assert client.delete("/api/users/me", headers=auth_headers).status_code == 204
    assert ("DELETE", f"/auth/v1/admin/users/{USER}") in supabase


def test_a_blocked_account_reads_and_stops_its_subscription(client, auth_headers, supabase, profile):
    profile["is_blocked"] = True
    assert client.get("/api/users/me/subscription", headers=auth_headers).status_code == 200
    # 404: the routes ran and this account has no Stripe customer. A refusal would be 403.
    for path in ("create-portal-session", "cancel-subscription"):
        assert client.post(f"/api/stripe/{path}", json={}, headers=auth_headers).status_code == 404


def test_a_blocked_account_cancels_its_stripe_plan(client, auth_headers, transport, profile, stripe_account):  # noqa: F811
    transport(lambda request: httpx.Response(
        200, json=[{"stripe_customer_id": CUSTOMER}] if request.url.path.endswith("/stripe_customers") else []))
    profile["is_blocked"] = True
    res = client.post("/api/stripe/cancel-subscription", json={"immediately": True}, headers=auth_headers)
    assert res.status_code == 200
    assert stripe_account.subscriptions == {"sub_1": "canceled"}


def test_the_next_beat_ends_a_lesson_of_a_blocked_account(client, auth_headers, transport, profile):
    """200, not 403: the app keeps a refused beat and lets the lesson go on. The seconds still count."""
    state = {}
    transport(_time_backend(state, plan_level="starter", month_consumed=600))
    profile["is_blocked"] = True
    res = client.post("/api/users/me/lessons/fund-u1-l2/time/heartbeat",
                      json={"deltaSeconds": 15, "heartbeatId": "b1"}, headers=auth_headers)
    assert res.status_code == 200
    time = res.json()
    assert (time["expired"], time["remainingSeconds"], time["expiredReason"]) == (True, 0, "lesson")
    assert time["consumedSeconds"] == 15
    assert state["pool_added"] == [15]


def test_the_next_beat_ends_a_plantao_of_a_blocked_account(client, auth_headers, transport, profile):
    state = {}
    transport(_time_backend(state, plan_level="starter", month_consumed=600))
    profile["is_blocked"] = True
    res = _beat(client, auth_headers, "b1")
    assert res.status_code == 200
    assert res.json() == {
        "limitSeconds": 600, "consumedSeconds": 15, "remainingSeconds": 0, "limitedBy": "session",
        "expired": True, "expiredReason": "session", "isUnlimited": False, "streak": None,
    }
    assert state["pool_added"] == [15]


def test_a_blocked_account_gets_its_unused_plantao_time_back(
    wallet, client, auth_headers, transport, profile, monkeypatch,  # noqa: F811
):
    """The beat counts what was used, the wallet session is finished and the call is hung up."""
    hang_up = AsyncMock()
    monkeypatch.setattr(plantao_calls, "close_session", hang_up)
    calls = setup(transport, finish={**TIME, "remainingSeconds": 585})
    profile["is_blocked"] = True
    beat = {**HELD, "deltaSeconds": 15, "heartbeatId": "b1", "connected": True}
    res = client.post("/api/plantao/heartbeat", json=beat, headers=auth_headers)
    assert (res.status_code, res.json()["expired"], res.json()["remainingSeconds"]) == (200, True, 0)
    assert kinds(calls) == ["beat", "finish"]
    hang_up.assert_awaited_once_with(USER, HELD["sessionId"])
    assert client.post("/api/plantao/finish", json=HELD, headers=auth_headers).status_code == 200


def test_a_block_and_an_unblock_take_effect_within_a_minute(client, auth_headers, supabase, profile, monkeypatch):
    start = clock.now()

    def status_after(seconds: int) -> int:
        monkeypatch.setattr(clock, "now", lambda: start + timedelta(seconds=seconds))
        return client.get("/api/users/me/profile", headers=auth_headers).status_code

    allowed = status_after(0)
    assert allowed != 403
    profile["is_blocked"] = True
    assert status_after(60) == 403
    profile["is_blocked"] = False
    assert status_after(120) == allowed


def test_one_read_serves_a_minute_of_requests(client, auth_headers, transport, profile):
    """The answer is kept for the minute: the profile is not read again on the next request."""
    transport(lambda _: httpx.Response(200, json=[]))
    assert client.get("/api/plantao/history", headers=auth_headers).status_code != 403
    profile["is_blocked"] = True
    assert client.get("/api/plantao/history", headers=auth_headers).status_code != 403


def test_an_unreadable_profile_lets_the_account_in_and_is_logged(client, auth_headers, supabase, profile, caplog):
    profile["status"] = 500
    assert client.get("/api/users/me/subscription", headers=auth_headers).status_code == 200
    assert client.get("/api/users/me/streak", headers=auth_headers).status_code == 200
    assert f"account block unreadable for {USER}" in caplog.text


def test_an_unreadable_profile_lets_in_even_an_account_last_seen_as_blocked(
    client, auth_headers, supabase, profile, monkeypatch,
):
    """The owner may have unblocked it since: after its minute, an old answer refuses nobody."""
    start = clock.now()
    profile["is_blocked"] = True
    assert client.get("/api/users/me/streak", headers=auth_headers).status_code == 403
    profile["status"] = 500
    monkeypatch.setattr(clock, "now", lambda: start + timedelta(seconds=90))
    assert client.get("/api/users/me/streak", headers=auth_headers).status_code == 200


def test_a_block_is_of_one_account(client, mock_transport):
    other = "00000000-0000-0000-0000-000000000002"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("select") == "is_blocked,is_active":
            blocked = request.url.params["id"] == f"eq.{USER}"
            return httpx.Response(200, json=[{"is_blocked": blocked, "is_active": True}])
        return httpx.Response(200, json=[])

    mock_transport(handler, block_reads=True)
    for user_id, status in ((USER, 403), (other, 200), (USER, 403)):
        headers = {"Authorization": f"Bearer {make_token(user_id)}"}
        assert client.get("/api/users/me/streak", headers=headers).status_code == status


def test_a_blocked_account_opens_no_plantao_socket(enabled, google, client, transport, profile):  # noqa: F811
    transport(lambda _: httpx.Response(200, json=[]))
    profile["is_blocked"] = True
    with client.websocket_connect(LIVE) as socket:
        socket.send_json({"ticket": sealed("gemini"), "accessToken": make_token()})
        socket.send_json({"setup": {"model": "model"}})
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
    assert closed.value.code == 1008
    assert not google.sent
