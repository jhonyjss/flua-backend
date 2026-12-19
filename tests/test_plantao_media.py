"""Wallet relay contract without a live provider, microphone or user data."""
import asyncio
import json
import time
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from starlette.websockets import WebSocketDisconnect

from app.core.auth import AuthUser
from app.core.config import get_settings
from app.services import plantao
from app.services import plantao_calls as calls
from app.services import plantao_media as media
from app.services import plantao_ticket as tickets
from tests.conftest import make_token
from tests.test_plantao import SESSION_ID, USER_ID
from tests.test_plantao_gemini import EPHEMERAL_TOKEN, _start
from tests.test_plantao_wallet import FORM, setup

SDP = "v=0\r\ns=synthetic\r\n"
URL = "/api/plantao/connection"
LIVE = "/api/plantao/live"
ATTEMPT = str(uuid4())


@pytest.fixture
def enabled(monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "plantao_wallet_enabled", True)
    monkeypatch.setattr(cfg, "plantao_wallet_launch_at", "2020-01-01T00:00:00Z")
    monkeypatch.setattr(cfg, "plantao_media_key", Fernet.generate_key().decode())
    monkeypatch.setattr(cfg, "gemini_plantao_all", True)
    monkeypatch.setattr(cfg, "gemini_api_key", "synthetic")
    monkeypatch.setattr(calls, "lease", AsyncMock(return_value=(0.0, False)))
    for method in ("claim", "attach", "activate", "hangup", "close", "close_session", "remaining"):
        monkeypatch.setattr(calls, method, AsyncMock(return_value=20.0))


def sealed(provider="openai"):
    return tickets.protect({"provider": provider, "model": "model", "clientSecret": "private"},
                           USER_ID, SESSION_ID, ATTEMPT)["clientSecret"]


@pytest.mark.parametrize("provider", ["openai", "gemini"])
def test_session_exposes_only_a_scoped_ticket(enabled, provider, client, auth_headers, mock_transport):
    entries = setup(mock_transport)
    res = _start(client, auth_headers, providers=(provider,), plantao=FORM)
    assert res.status_code == 200
    assert "ek_live_abc" not in res.text and EPHEMERAL_TOKEN not in res.text
    body = res.json()
    assert body["provider"] == provider and body["mediaRelay"] is True
    ticket = tickets.read(body["clientSecret"], USER_ID, provider)
    assert ticket.session_id == SESSION_ID and ticket.attempt_id == dict(entries)["issue"]["p_attempt_id"]
    assert ticket.credential not in repr(ticket)
    assert res.headers["cache-control"] == "private, no-store"


@pytest.mark.parametrize("key", ["", "bad-key"])
def test_bad_key_cannot_open_or_sell(enabled, key, client, auth_headers, mock_transport):
    get_settings().plantao_media_key = key
    entries = setup(mock_transport)
    assert _start(client, auth_headers, plantao=FORM).status_code == 503
    assert client.get("/api/revenuecat/wallet", headers=auth_headers).json() == {"enabled": False}
    assert not entries


def test_binding_and_expiry(enabled, monkeypatch):
    value = sealed()
    for bad, owner, provider in [(value, "other", "openai"), (value, USER_ID, "gemini"),
                                 (value[:15] + "abc" + value[18:], USER_ID, "openai"),
                                 ("ek_direct", USER_ID, "openai")]:
        with pytest.raises(HTTPException):
            tickets.read(bad, owner, provider)
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 32)
    with pytest.raises(HTTPException):
        tickets.read(value, USER_ID, "openai")


def test_post_scope_and_no_user_issued_call_id(enabled, client, auth_headers):
    body = {"ticket": sealed(), "sdpOffer": SDP}
    assert client.post(URL, json=body).status_code == 401
    assert client.post(URL, json={**body, "ticket": sealed("gemini")}, headers=auth_headers).status_code == 403
    assert client.post(URL, json={**body, "callId": "other"}, headers=auth_headers).status_code == 422
    invalid = client.post(URL, json={**body, "sdpOffer": "private-invalid-sdp"}, headers=auth_headers)
    assert invalid.status_code == 422 and "private-invalid-sdp" not in invalid.text
    assert invalid.headers["cache-control"] == "private, no-store"
    calls.claim.assert_not_called()


@pytest.mark.asyncio
async def test_hangup_at_deadline_without_heartbeat(enabled, mock_transport):
    def check(req):
        assert req.url == media.OPENAI and req.headers["Authorization"] == "Bearer private"
        assert req.content.decode() == SDP
        return httpx.Response(201, headers={"location": "/v1/realtime/calls/rtc_demo"}, text=SDP)

    mock_transport(check)
    calls.remaining.return_value = 0.02
    answer = await media.negotiate(AuthUser(id=USER_ID), sealed(), SDP)
    assert answer == SDP
    calls.attach.assert_awaited_once_with(ATTEMPT, "rtc_demo")
    await asyncio.wait_for(asyncio.gather(*media._tasks), 1)
    calls.close.assert_awaited_once_with(ATTEMPT)


@pytest.mark.asyncio
async def test_release_despite_db_outage_or_finish(enabled):
    calls.close.side_effect = plantao.PlantaoUnavailable
    ticket = tickets.read(sealed(), USER_ID, "openai")
    worker = asyncio.create_task(media._control_openai(ticket, 50, "rtc_demo"))
    await asyncio.sleep(0)
    await media.close_session(USER_ID, SESSION_ID)
    await asyncio.wait_for(worker, 1)
    calls.hangup.assert_awaited_once_with("rtc_demo")


@pytest.mark.asyncio
async def test_no_answer_on_failed_attach(enabled, mock_transport):
    mock_transport(lambda _: httpx.Response(201, headers={"location": "/calls/rtc_demo"}, text=SDP))
    calls.attach.side_effect = plantao.PlantaoUnavailable
    with pytest.raises(plantao.PlantaoUnavailable):
        await media.negotiate(AuthUser(id=USER_ID), sealed(), SDP)
    calls.hangup.assert_awaited_once_with("rtc_demo")
    calls.close.assert_awaited_once_with(ATTEMPT)


@pytest.mark.asyncio
async def test_replayed_ticket_never_reaches_provider(enabled, mock_transport):
    spy = Mock()
    mock_transport(spy)
    calls.claim.side_effect = plantao.PlantaoUnavailable
    with pytest.raises(plantao.PlantaoUnavailable):
        await media.negotiate(AuthUser(id=USER_ID), sealed(), SDP)
    spy.assert_not_called()


class Google:
    def __init__(self):
        self.sent = []
        self.closed = False

    async def send(self, raw):
        self.sent.append(json.loads(raw))

    async def recv(self):
        return b'{"setupComplete":{"sessionId":"hidden"}}'

    async def __aiter__(self):
        yield b'{"sessionResumptionUpdate":{"newHandle":"hidden"}}'
        yield b'{"serverContent":{"turnComplete":true}}'
        await asyncio.Event().wait()


@pytest.fixture
def google(monkeypatch):
    provider = Google()

    @asynccontextmanager
    async def connect(url, **kwargs):
        assert url == media.GEMINI + "?access_token=private"
        try:
            yield provider
        finally:
            provider.closed = True

    monkeypatch.setattr(media.websockets, "connect", connect)
    return provider


def test_relay_filters_setup_and_expires_even_with_no_client_events(enabled, google, client):
    calls.remaining.return_value = .08
    with client.websocket_connect(LIVE) as socket:
        socket.send_json({"ticket": sealed("gemini"), "accessToken": make_token()})
        socket.send_json({"setup": {"model": "different", "sessionResumption": {"handle": "other"}}})
        assert socket.receive_json() == {"setupComplete": {}}
        calls.activate.assert_awaited_once_with(ATTEMPT)
        assert socket.receive_json() == {"serverContent": {"turnComplete": True}}
        with pytest.raises(WebSocketDisconnect):
            socket.receive_json()
    assert google.sent == [{"setup": {"model": "models/model"}}] and google.closed
    calls.close.assert_awaited_once_with(ATTEMPT)


def test_relay_forbids_wrong_owner(enabled, google, client):
    with client.websocket_connect(LIVE) as socket:
        socket.send_json({"ticket": sealed("gemini"), "accessToken": make_token(str(uuid4()))})
        with pytest.raises(WebSocketDisconnect):
            socket.receive_json()
    assert not google.sent
    calls.claim.assert_not_called()


@pytest.mark.asyncio
async def test_confirmation_at_edge_of_provisional_lease(enabled):
    calls.lease.return_value = (.05, False)
    ticket = tickets.read(sealed(), USER_ID, "openai")
    start = time.monotonic()
    await media._watch(ticket, .025)
    assert time.monotonic() - start >= .065
    calls.lease.assert_awaited_once_with(ATTEMPT)


@pytest.mark.parametrize("message", [
    {"setup": {}},
    {"clientContent": {"turns": [{"role": "model", "parts": [{"text": "test"}]}], "turnComplete": True}},
    {"realtimeInput": {"video": {"data": "AAAA"}}},
    {"realtimeInput": {"audio": {"mimeType": "audio/pcm;rate=16000", "data": "AA=="}}},
    {"realtimeInput": {"activityStart": {}, "video": {}}},
])
def test_unneeded_media_rejected(message):
    with pytest.raises(ValueError):
        media._input_size(message)


def test_client_messages():
    assert media._input_size({"realtimeInput": {"audio": {"mimeType": "audio/pcm;rate=16000", "data": "AAA="}}}) == 2
    assert media._input_size({"realtimeInput": {"activityStart": {}}})
    assert media._input_size({"clientContent": {"turns": [{"role": "user", "parts": [{"text": "Hi"}]}],
                                               "turnComplete": True}})
