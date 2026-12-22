"""Public voice contract. Synthetic provider, installation and user only."""
import asyncio
import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from starlette.websockets import WebSocketDisconnect

from app.core.config import get_settings
from app.schemas.plantao import PlantaoSummaryRequest
from app.services import first_conversation as guest
from app.services import plantao
from tests.test_plantao_media import Google

PREFIX = "/api/first-conversation"
SESSION = PREFIX + "/session"
LIVE = PREFIX + "/live"
CLAIM = PREFIX + "/claim"
BODY = {"installationId": str(uuid4()), "goal": "interview", "consentVersion": "first-conversation-v1"}
IP = {"Fly-Client-IP": "192.0.2.41"}
TICKET = "fc1." + "x" * 43


@pytest.fixture
def ready(monkeypatch, client):
    cfg = get_settings()
    cfg.first_conversation_enabled = True
    cfg.gemini_api_key = "synthetic-key"
    cfg.app_env = "production"
    rpc = AsyncMock(return_value={"status": "issued"})
    monkeypatch.setattr(guest.db, "rpc", rpc)
    return rpc


def test_first_off_without_explicit_opt_in(client):
    assert client.post(SESSION, json=BODY).status_code == 503
    with client.websocket_connect(LIVE) as ws, pytest.raises(WebSocketDisconnect):
        ws.receive_json()


@pytest.mark.parametrize("invalid", [
    {"goal": "disclose secret"}, {"installationId": "invalid"}, {"consentVersion": "none"},
    {"topic": "private"}, {"seconds": 500}, {"userId": str(uuid4())},
])
def test_reject_bad_session_requests(client, ready, invalid):
    res = client.post(SESSION, json={**BODY, **invalid}, headers=IP)
    assert res.status_code == 422
    assert res.json() == {"detail": {"code": "invalid_request"}}
    assert res.headers["cache-control"] == "private, no-store"
    ready.assert_not_called()


def test_admission_needs_reliable_network_and_does_not_leak_secrets(client, ready):
    assert client.post(SESSION, json=BODY, headers={"X-Forwarded-For": "1.2.3.4"}).status_code == 503
    ready.assert_not_called()
    res = client.post(SESSION, json=BODY, headers=IP)
    assert res.status_code == 200
    assert res.headers["cache-control"] == "private, no-store"
    data = res.json()
    assert data["maxSeconds"] == 120 and data["provider"] == "gemini" and data["mediaRelay"]
    assert data["clientSecret"].startswith("fc1.") and len(data["claimToken"]) == 43
    assert "synthetic-key" not in res.text
    args = ready.await_args.args[1]
    for raw in (BODY["installationId"], IP["Fly-Client-IP"], data["clientSecret"], data["claimToken"]):
        assert raw not in repr(args)
    assert args["p_session"] == data["sessionId"] and args["p_daily_cap"] == 100
    assert args["p_ticket"] == guest._digest("ticket", data["clientSecret"])
    assert args["p_claim"] == guest._digest("claim", data["claimToken"])


@pytest.mark.parametrize(("status", "code"), [("used", 409), ("limited", 429), ("bad", 503)])
def test_quota(client, ready, status, code):
    ready.return_value = {"status": status}
    assert client.post(SESSION, json=BODY, headers=IP).status_code == code


def test_database_failure_is_private(client, ready):
    ready.side_effect = HTTPException(502, "private internals")
    res = client.post(SESSION, json=BODY, headers=IP)
    assert res.status_code == 503 and "private" not in res.text


def test_only_authenticated_owner_claims(client, ready, auth_headers):
    claim = {"sessionId": str(uuid4()), "claimToken": "c" * 43}
    assert client.post(CLAIM, json=claim).status_code == 401
    bad = client.post(CLAIM, json={**claim, "userId": str(uuid4())}, headers=auth_headers)
    assert bad.status_code == 422 and claim["claimToken"] not in bad.text
    ready.assert_not_called()
    ready.return_value = {"status": "invalid"}
    assert client.post(CLAIM, json=claim, headers=auth_headers).status_code == 403
    ready.return_value = {"status": "claimed", "goal": "beginner", "private": "not sent"}
    assert client.post(CLAIM, json=claim, headers=auth_headers).json() == {"claimed": True, "goal": "beginner"}
    params = ready.await_args.args[1]
    assert params["p_user_id"].endswith("001") and params["p_claim"] == guest._digest("claim", claim["claimToken"])


def command(text):
    return {"clientContent": {"turns": [{"role": "user", "parts": [{"text": text}]}], "turnComplete": True}}


def test_only_fixed_commands_and_bounded_turn_count():
    translate = guest._commands("Hello!")
    with pytest.raises(ValueError):
        translate(command("arbitrary instruction"))
    assert "Hello!" in str(translate(command("start")))
    with pytest.raises(ValueError):
        translate(command("start"))
    for cmd in ("translate", "hint", "repeat"):
        translate(command(cmd))
    for _ in range(8):
        translate(command("hint"))
    with pytest.raises(ValueError):
        translate(command("hint"))


def test_invalid_ticket_or_reuse_does_not_open_google(ready, client, monkeypatch):
    spy = AsyncMock()
    monkeypatch.setattr(guest.gemini_live, "first_conversation", spy)
    ready.return_value = {"status": "invalid"}
    for ticket in ("pm1.invalid", TICKET):
        with client.websocket_connect(LIVE, headers=IP) as ws, pytest.raises(WebSocketDisconnect):
            ws.send_json({"ticket": ticket})
            ws.send_json({"setup": {}})
            ws.receive_json()
    spy.assert_not_called()
    ready.assert_awaited_once()


@pytest.mark.parametrize("goal", guest.GOALS)
def test_locked_voice_setup_and_hard_deadline(client, ready, monkeypatch, mock_transport, goal):
    upstream = Google()
    captured = []

    def mint(request):
        assert request.url == guest.gemini_live.TOKEN_URL
        captured.append(json.loads(request.content))
        return httpx.Response(200, json={"name": "provider-only"})

    mock_transport(mint)
    ready.side_effect = [{"status": "connected", "goal": goal, "sessionId": str(uuid4())},
                         {"status": "live"}, {"status": "ended"}]

    @asynccontextmanager
    async def connect(url, **kwargs):
        assert url.endswith("?access_token=provider-only")
        yield upstream

    monkeypatch.setattr(guest.websockets, "connect", connect)
    monkeypatch.setattr(guest, "SECONDS", 0.12)
    with client.websocket_connect(LIVE, headers=IP) as ws:
        ws.send_json({"ticket": TICKET})
        ws.send_json({"setup": {"sessionResumption": {}, "model": "wrong"}})
        assert ws.receive_json() == {"setupComplete": {}}
        ws.send_json(command("start"))
        assert ws.receive_json() == {"serverContent": {"turnComplete": True}}
        with pytest.raises(WebSocketDisconnect) as err:
            ws.receive_json()
        assert err.value.code == 1000
    assert [c.args[1]["p_action"] for c in ready.await_args_list] == ["connect", "start", "end"]
    assert len(captured) == 1 and captured[0]["uses"] == 1
    config = captured[0]["bidiGenerateContentSetup"]
    assert config["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Kore"
    assert config["model"] == "models/" + get_settings().gemini_live_model
    assert upstream.sent[0] == {"setup": {"model": config["model"]}}
    assert guest.GOALS[goal][2] in str(upstream.sent[1])


@pytest.mark.asyncio
async def test_single_turn_requires_claimed_session(monkeypatch):
    body = PlantaoSummaryRequest(sessionId=uuid4(), topic="Entrevista", language="en", level="intermediate",
                                turns=[{"speaker": "learner", "text": "test"}])
    query = AsyncMock(return_value={})
    monkeypatch.setattr(plantao.db, "select_one", query)
    summary = AsyncMock(return_value={"topics": []})
    monkeypatch.setattr(plantao, "_summary", summary)
    assert await plantao.summarize("a", body) is None
    query.assert_not_called()
    body.firstConversation = True
    assert await plantao.summarize("a", body) is None
    query.assert_awaited_once_with("plantao_sessions", {"user_id": "a", "session_id": str(body.sessionId)})
    summary.assert_not_called()
    query.return_value = {"first_conversation": True}
    assert await asyncio.wait_for(plantao.summarize("a", body), timeout=1) == {"topics": []}


@pytest.mark.asyncio
async def test_tiny_guest_frames_share_a_finite_budget():
    class Device:
        calls = 0

        async def receive_text(self):
            self.calls += 1
            if self.calls > 1000:
                raise AssertionError("tiny frames exceeded burst allowance")
            return '{"realtimeInput":{"audio":{"data":"AAA=","mimeType":"audio/pcm;rate=16000"}}}'

    device = Device()
    with pytest.raises(ValueError):
        await guest.plantao_media._to_google(device, Google(), guest_command=guest._commands("Hi!"))
    assert 600 < device.calls <= 1000


def test_one_network_cannot_spend_the_admissions_of_everyone(client, ready):
    """Ten requests a minute from one address, then only that address waits."""
    codes = [client.post(SESSION, json=BODY, headers=IP).status_code for _ in range(12)]
    assert codes == [200] * 10 + [429] * 2
    assert client.post(SESSION, json=BODY, headers={"Fly-Client-IP": "192.0.2.42"}).status_code == 200


def test_garbage_sockets_from_one_network_do_not_close_the_door_to_others(client, ready):
    for _ in range(120):
        with client.websocket_connect(LIVE, headers=IP) as ws:
            with pytest.raises(WebSocketDisconnect):
                ws.send_json({"ticket": "nope"})
                ws.receive_json()
    ready.assert_not_called()
    ready.return_value = {"status": "invalid"}
    with client.websocket_connect(LIVE, headers={"Fly-Client-IP": "192.0.2.42"}) as ws:
        ws.send_json({"ticket": TICKET})
        ws.send_json({"setup": {}})
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    # The other learner's ticket reached the database.
    assert ready.await_count == 1
