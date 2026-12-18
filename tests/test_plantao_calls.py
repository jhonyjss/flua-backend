"""Server-owned voice. Synthetic PostgREST and OpenAI transports only."""
import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException

from app.core.config import get_settings
from app.services import plantao
from app.services import plantao_calls as calls

pytestmark = pytest.mark.asyncio
USER, SESSION, ATTEMPT = (str(uuid4()) for _ in range(3))
JOB = {"attempt": ATTEMPT, "call": "rtc_1-abc", "lease": str(uuid4())}
OK = {"ok": True, "jobs": []}


@pytest.fixture
def rpc(monkeypatch):
    rpc = AsyncMock(return_value=OK)
    monkeypatch.setattr(calls.db, "rpc", rpc)
    return rpc


@pytest.mark.parametrize("provider", ["gemini", "openai"])
async def test_claim_and_activation_use_the_same_server_attempt(rpc, provider):
    await calls.claim(USER, SESSION, ATTEMPT, provider)
    rpc.assert_awaited_once_with("plantao_call", {
        "p_action": "claim", "p_attempt_id": ATTEMPT, "p_user_id": USER, "p_session_id": SESSION,
        "p_provider": provider,
    })
    if provider == "openai":
        await calls.attach(ATTEMPT, JOB["call"])
        rpc.assert_awaited_with("plantao_call", {
            "p_action": "attach", "p_attempt_id": ATTEMPT, "p_call_id": JOB["call"],
        })
    else:
        await calls.activate(ATTEMPT)
        rpc.assert_awaited_with("plantao_call", {"p_action": "activate", "p_attempt_id": ATTEMPT})
    await calls.close_session(USER, SESSION)
    rpc.assert_awaited_with("plantao_call", {
        "p_action": "close_session", "p_user_id": USER, "p_session_id": SESSION,
    })
    await calls.close(ATTEMPT)
    rpc.assert_awaited_with("plantao_call", {"p_action": "close", "p_attempt_id": ATTEMPT})


@pytest.mark.parametrize("bad", [None, {}, [], {"ok": False}, {"ok": 1}, {"ok": True}, {"ok": True, "jobs": "x"}])
async def test_invalid_claim_cannot_open_media(rpc, bad):
    rpc.return_value = bad
    with pytest.raises(plantao.PlantaoUnavailable):
        await calls.claim(USER, SESSION, ATTEMPT, "gemini")


async def test_unsupported_provider_or_invalid_identifier_never_reaches_the_network(rpc, mock_transport):
    mock_transport(lambda _: pytest.fail("unexpected outgoing call"))
    with pytest.raises(plantao.PlantaoUnavailable):
        await calls.claim(USER, SESSION, ATTEMPT, "other")
    for value in ["", "../", "id?x=y", "a/b", "hello\n", "a"*201, None, 1]:
        with pytest.raises(plantao.PlantaoUnavailable):
            await calls.attach(ATTEMPT, value)
        with pytest.raises(plantao.PlantaoUnavailable):
            await calls.hangup(value)
    rpc.assert_not_called()


async def test_rejected_attach_after_finish_does_not_return_sdp_authorization(rpc):
    rpc.return_value = {"ok": False}
    with pytest.raises(plantao.PlantaoUnavailable):
        await calls.attach(ATTEMPT, JOB["call"])
    with pytest.raises(plantao.PlantaoUnavailable):
        await calls.activate(ATTEMPT)


@pytest.mark.parametrize("seconds", [0, 0.1, 19.05, 45, 600])
async def test_clock_is_conservative_even_when_query_is_slow(monkeypatch, rpc, seconds):
    rpc.return_value = {"seconds": seconds}
    ticks = iter((100.5, 100.75))
    # Keep asyncio's own monotonic clock intact.
    monkeypatch.setattr(calls, "time", type("Clock", (), {"monotonic": lambda: next(ticks)}))
    assert await calls.remaining(ATTEMPT) == pytest.approx(max(0, seconds - 0.25))
    rpc.assert_awaited_once_with("plantao_call", {"p_action": "remaining", "p_attempt_id": ATTEMPT})


@pytest.mark.parametrize("seconds", [True, -1, 601, "12", float("nan"), float("inf"), None])
async def test_invalid_clock_closes_access(rpc, seconds):
    rpc.return_value = {"seconds": seconds}
    with pytest.raises(plantao.PlantaoUnavailable):
        await calls.remaining(ATTEMPT)


async def test_rpc_and_hangup_errors_do_not_expose_credentials(rpc, mock_transport, caplog):
    secret = "sensitive-provider-details"
    rpc.side_effect = HTTPException(502, secret)
    with pytest.raises(plantao.PlantaoUnavailable) as error:
        await calls.remaining(ATTEMPT)
    assert secret not in str(error.value) + caplog.text

    def handler(request):
        raise httpx.ReadTimeout(secret)

    mock_transport(handler)
    with pytest.raises(plantao.PlantaoUnavailable) as error:
        await calls.hangup(JOB["call"])
    assert secret not in str(error.value) + caplog.text
    get_settings().openai_api_key = ""
    with pytest.raises(plantao.PlantaoUnavailable):
        await calls.hangup(JOB["call"])


@pytest.mark.parametrize("status", [200, 204, 404, 410])
@pytest.mark.parametrize("action", ["claim", "close", "sweep", "close_session"])
async def test_fenced_hangup_acknowledged_only_after_provider_confirmation(rpc, mock_transport, action, status):
    rpc.side_effect = [{"ok": True, "jobs": [JOB]}, {"ok": True}]

    def handler(request):
        assert request.method == "POST"
        assert str(request.url) == "https://api.openai.com/v1/realtime/calls/rtc_1-abc/hangup"
        assert request.headers["Authorization"] == "Bearer " + get_settings().openai_api_key
        assert rpc.await_count == 1
        return httpx.Response(status)

    mock_transport(handler)
    if action == "sweep":
        await calls.sweep()
    elif action == "close_session":
        await calls.close_session(USER, SESSION)
    elif action == "claim":
        await calls.claim(USER, SESSION, str(uuid4()), "gemini")
    else:
        await calls.close(ATTEMPT)
    rpc.assert_awaited_with("plantao_call", {
        "p_action": "ack", "p_attempt_id": ATTEMPT, "p_lease_id": JOB["lease"],
    })


@pytest.mark.parametrize("status", [301, 400, 401, 403, 429, 500])
async def test_restart_recovers_failure_without_ack_or_redirect(rpc, mock_transport, status):
    replacement = {**JOB, "lease": str(uuid4())}
    rpc.side_effect = [{"ok": True, "jobs": [JOB]}, {"ok": True, "jobs": [replacement]}, {"ok": True}]
    statuses = iter([status, 200])

    def handler(request):
        assert request.url.host == "api.openai.com"
        return httpx.Response(next(statuses), headers={"Location": "https://invalid.example.test/"})

    mock_transport(handler)
    with pytest.raises(plantao.PlantaoUnavailable):
        await calls.close(ATTEMPT)
    assert rpc.await_count == 1
    await calls.sweep()
    assert [call.args[1]["p_action"] for call in rpc.await_args_list] == ["close", "sweep", "ack"]
    assert rpc.await_args.args[1]["p_lease_id"] == replacement["lease"]


async def test_one_bad_delivery_does_not_block_the_rest_of_the_batch(rpc, mock_transport):
    rpc.side_effect = [{"ok": True, "jobs": [{**JOB, "call": "bad/id"}, JOB]}, {"ok": True}]
    mock_transport(lambda request: httpx.Response(200))
    with pytest.raises(plantao.PlantaoUnavailable):
        await calls.sweep()
    assert rpc.await_args.args[1]["p_lease_id"] == JOB["lease"]


async def test_worker_shutdown_leaves_unconfirmed_calls_for_another_worker(rpc, mock_transport):
    started = asyncio.Event()

    async def handler(request):
        started.set()
        await asyncio.Event().wait()

    rpc.return_value = {"ok": True, "jobs": [JOB]}
    mock_transport(handler)
    worker = asyncio.create_task(calls.sweep())
    await asyncio.wait_for(started.wait(), 1)
    worker.cancel()
    with pytest.raises(asyncio.CancelledError):
        await worker
    rpc.assert_awaited_once_with("plantao_call", {"p_action": "sweep"})
