"""Controlled media for metered Plantão sessions. No credential in client URLs or logs."""
import asyncio
import base64
import json
import logging
import re
from contextlib import suppress
from urllib.parse import quote

import websockets
from fastapi import WebSocket
from fastapi.security import HTTPAuthorizationCredentials

from app.core.auth import AuthUser, get_current_user
from app.core.http import http_client
from app.core.rate_limit import check_rate_limit
from app.services import plantao, plantao_wallet
from app.services import plantao_calls as calls
from app.services import plantao_ticket as tickets

logger = logging.getLogger(__name__)
GEMINI = ("wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta."
          "GenerativeService.BidiGenerateContentConstrained")
OPENAI = "https://api.openai.com/v1/realtime/calls"
_tasks: set[asyncio.Task] = set()
_signals: dict[tuple[str, str], set[asyncio.Event]] = {}


async def recover():
    """An independent process can deliver pending hangups even after a crash."""
    while True:
        try:
            await calls.sweep()
        except plantao.PlantaoUnavailable:
            logger.warning("Plantão media recovery unavailable")
        await asyncio.sleep(2)


async def shutdown():
    for task in tuple(_tasks):
        task.cancel()
    await asyncio.gather(*tuple(_tasks), return_exceptions=True)


async def close_session(user_id: str, session_id: str):
    for signal in tuple(_signals.get((user_id, session_id), ())):
        signal.set()
    await calls.close_session(user_id, session_id)


async def _watch(ticket: tickets.Ticket, seconds: float):
    """Fail closed on a stale clock. The database also detects finishes on other machines."""
    key = ticket.user_id, ticket.session_id
    stop = asyncio.Event()
    group = _signals.setdefault(key, set())
    group.add(stop)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    renewable = ticket.provider == "openai"
    try:
        while not stop.is_set() and deadline > loop.time():
            try:
                async with asyncio.timeout_at(deadline):
                    try:
                        await asyncio.wait_for(stop.wait(), timeout=1.0)
                        return
                    except TimeoutError:
                        pass
                    seconds, renewable = await calls.lease(ticket.attempt_id)
            except TimeoutError:
                if not renewable or stop.is_set():
                    return
                # Confirmation may have landed after the final poll on another replica.
                # Confirm once on a soft lease. An outage never grants a new lease.
                try:
                    async with asyncio.timeout(0.35):
                        seconds, renewable = await calls.lease(ticket.attempt_id)
                except TimeoutError:
                    return
            deadline = loop.time() + seconds
    finally:
        group.discard(stop)
        if not group:
            _signals.pop(key, None)


async def _release(ticket: tickets.Ticket, call_id: str | None = None):
    try:
        await calls.close(ticket.attempt_id)
    except plantao.PlantaoUnavailable:
        logger.warning("Plantão media close pending recovery")
        if call_id:
            # Even if the accounting database is unreachable, stop a live provider.
            with suppress(plantao.PlantaoUnavailable):
                await calls.hangup(call_id)


async def _control_openai(ticket: tickets.Ticket, seconds: float, call_id: str):
    try:
        await _watch(ticket, seconds)
    except plantao.PlantaoUnavailable:
        logger.warning("Plantão media watcher unavailable")
    finally:
        await _release(ticket, call_id)


async def _claim(ticket: tickets.Ticket):
    if not plantao_wallet.enabled():
        raise plantao.PlantaoUnavailable
    await calls.claim(ticket.user_id, ticket.session_id, ticket.attempt_id, ticket.provider)


async def negotiate(user: AuthUser, value: str, offer: str) -> str:
    ticket = tickets.read(value, user.id, "openai")
    await _claim(ticket)
    call_id = None
    handed_off = False
    try:
        async with asyncio.timeout(18), http_client(timeout=16) as client:
            response = await client.post(
                OPENAI, content=offer.encode(),
                headers={"Authorization": f"Bearer {ticket.credential}", "Content-Type": "application/sdp"},
            )
        candidate = response.headers.get("location", "").rstrip("/").split("/")[-1]
        if response.status_code != 201 or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", candidate):
            raise plantao.PlantaoUnavailable
        call_id = candidate
        if not response.text.startswith("v=0"):
            raise plantao.PlantaoUnavailable
        # Persist the trusted provider id before the device can exchange audio.
        await calls.attach(ticket.attempt_id, call_id)
        seconds = await calls.remaining(ticket.attempt_id)
        if seconds <= 0:
            raise plantao.PlantaoUnavailable
        task = asyncio.create_task(_control_openai(ticket, seconds, call_id))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
        handed_off = True
        return response.text
    except Exception as exc:  # noqa: BLE001 - sanitize upstream errors
        logger.info("Plantão negotiation stopped (%s)", type(exc).__name__)
        raise plantao.PlantaoUnavailable from None
    finally:
        if not handed_off:
            if call_id:
                with suppress(plantao.PlantaoUnavailable):
                    await calls.hangup(call_id)
            await _release(ticket)


async def _read(ws: WebSocket, limit: int) -> dict:
    raw = await ws.receive_text()
    if len(raw) > limit:
        raise ValueError
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise TypeError
    return parsed


async def _authenticate(ws: WebSocket) -> tickets.Ticket:
    hello = await _read(ws, 32768)
    token, value = hello.get("accessToken"), hello.get("ticket")
    if not isinstance(token, str) or not isinstance(value, str):
        raise TypeError
    user = await get_current_user(HTTPAuthorizationCredentials(scheme="Bearer", credentials=token))
    if not check_rate_limit(f"plantao_live:{user.id}", 12, 60):
        raise ValueError
    return tickets.read(value, user.id, "gemini")


def _input_size(message: dict) -> int:
    """Only the microphone and the text turns emitted by the Plantão client."""
    match message:
        case {"realtimeInput": {"audio": {"data": str(data), "mimeType": "audio/pcm;rate=16000"}}}:
            raw = base64.b64decode(data, validate=True)
            allowed = {"realtimeInput": {"audio": {"data": data, "mimeType": "audio/pcm;rate=16000"}}}
            if message == allowed and raw and len(raw) % 2 == 0:
                return len(raw)
        case {"clientContent": {"turns": [{"parts": [{"text": str(text)}]}], "turnComplete": bool(done)}}:
            turn = {"role": "user", "parts": [{"text": text}]}
            if 0 < len(text) <= 4096 and message == {"clientContent": {"turns": [turn], "turnComplete": done}}:
                return 8000
        case _:
            if message in ({"realtimeInput": {"activityStart": {}}}, {"realtimeInput": {"activityEnd": {}}}):
                return 1000
    raise ValueError


async def _to_google(ws: WebSocket, upstream, *, guest_command=None):
    # 16 kHz mono PCM16 uses 32 KB/s. Allow speech bursts and control messages.
    loop = asyncio.get_running_loop()
    allowance, updated = 192000, loop.time()
    while True:
        message = await _read(ws, 256 * 1024)
        now = loop.time()
        cost = _input_size(message)
        # Anonymous clients must also pay a floor per frame. Otherwise one PCM
        # sample at a time could exhaust the provider long before the byte cap.
        if guest_command is not None:
            cost = max(cost, 320)
        allowance = min(192000, allowance + (now - updated) * 40000) - cost
        updated = now
        if allowance < 0:
            raise ValueError
        if guest_command is not None and "clientContent" in message:
            message = guest_command(message)
        await upstream.send(json.dumps(message))


async def _to_device(ws: WebSocket, upstream):
    async for raw in upstream:
        message = json.loads(raw)
        if "error" in message:
            return
        # A client cannot resume around a second authorization or change the session.
        message.pop("sessionResumptionUpdate", None)
        if message:
            await ws.send_json(message)


async def _bridge(ws: WebSocket, upstream, ticket: tickets.Ticket):
    # Only the server's credential and model can configure the upstream.
    model = "models/" + ticket.model.removeprefix("models/")
    await upstream.send(json.dumps({"setup": {"model": model}}))
    ready = json.loads(await asyncio.wait_for(upstream.recv(), 8))
    if "setupComplete" not in ready:
        raise ValueError
    await calls.activate(ticket.attempt_id)
    seconds = await calls.remaining(ticket.attempt_id)
    if seconds <= 0:
        raise ValueError
    watch = asyncio.create_task(_watch(ticket, seconds))
    tasks = [watch]
    try:
        async def deliver():
            await ws.send_json({"setupComplete": {}})
            await _to_device(ws, upstream)

        tasks.extend([asyncio.create_task(deliver()), asyncio.create_task(_to_google(ws, upstream))])
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def relay(ws: WebSocket):
    await ws.accept()
    code = 1008
    ticket = None
    try:
        async with asyncio.timeout(6):
            candidate = await _authenticate(ws)
            setup = await _read(ws, 2048)
            if not isinstance(setup.get("setup"), dict):
                raise TypeError
            await _claim(candidate)
            ticket = candidate
        code = 1011
        url = GEMINI + "?access_token=" + quote(ticket.credential, safe="")
        async with websockets.connect(url, open_timeout=8, close_timeout=1, max_size=2**20) as upstream:
            await _bridge(ws, upstream, ticket)
            code = 1000
    except Exception as exc:  # noqa: BLE001 - never propagate an upstream URL, payload or credential
        logger.info("Plantão socket stopped (%s)", type(exc).__name__)
    finally:
        if ticket:
            await _release(ticket)
        with suppress(Exception):
            await ws.close(code=code)
