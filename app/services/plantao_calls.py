"""Server-owned Plantão media lifecycle. PostgreSQL owns deadlines, fencing and hangup retries.

Only the server negotiates OpenAI calls. An SDP response must stay private until attach succeeds.
The Gemini relay activates at setupComplete and stops forwarding on expiry or a failed clock read.
Closing media never releases money. The wallet's finish/expiry path owns accounting.
"""
import asyncio
import re
import time
from uuid import UUID

from app.core.config import get_settings
from app.core.http import http_client
from app.services import plantao
from app.services import supabase_admin as db

_CALL_ID = re.compile(r"[A-Za-z0-9_-]{1,200}")
_RPC_TIMEOUT = 3.0
_HANGUP_TIMEOUT = 3.0


async def _rpc(action: str, **parameters) -> dict:
    try:
        async with asyncio.timeout(_RPC_TIMEOUT):
            result = await db.rpc("plantao_call", {"p_action": action, **parameters})
    except Exception:  # noqa: BLE001 -- opaque boundary, cancellations propagate
        # Neither PostgREST diagnostics nor provider response bodies belong in app errors.
        raise plantao.PlantaoUnavailable from None
    if not isinstance(result, dict) or (action != "remaining" and result.get("ok") is not True):
        raise plantao.PlantaoUnavailable
    return result


def _call_id(value: str) -> str:
    if not isinstance(value, str) or not _CALL_ID.fullmatch(value):
        raise plantao.PlantaoUnavailable
    return value


async def hangup(call_id: str) -> None:
    """End a server-negotiated call, including emergency cleanup when attach cannot commit."""
    key = get_settings().openai_api_key
    if not key:
        raise plantao.PlantaoUnavailable
    url = f"https://api.openai.com/v1/realtime/calls/{_call_id(call_id)}/hangup"
    try:
        async with asyncio.timeout(_HANGUP_TIMEOUT), http_client(timeout=_HANGUP_TIMEOUT) as client:
            response = await client.post(url, headers={"Authorization": f"Bearer {key}"}, follow_redirects=False)
    except Exception:  # noqa: BLE001 -- opaque boundary, cancellations propagate
        raise plantao.PlantaoUnavailable from None
    if not response.is_success and response.status_code not in (404, 410):
        raise plantao.PlantaoUnavailable


async def _deliver(job: dict) -> None:
    try:
        attempt, lease = str(UUID(job["attempt"])), str(UUID(job["lease"]))
        call_id = _call_id(job["call"])
    except (AttributeError, KeyError, TypeError, ValueError):
        raise plantao.PlantaoUnavailable from None
    await hangup(call_id)
    await _rpc("ack", p_attempt_id=attempt, p_lease_id=lease)


async def _drain(action: str, **parameters) -> None:
    result = await _rpc(action, **parameters)
    jobs = result.get("jobs")
    if not isinstance(jobs, list) or len(jobs) > 32:
        raise plantao.PlantaoUnavailable
    # Each job has an 8 s database lease. Run the bounded batch concurrently so that a slow
    # provider request cannot block the others. Failed or cancelled jobs are reclaimed by sweep.
    results = await asyncio.gather(*(_deliver(job) for job in jobs), return_exceptions=True)
    if any(isinstance(item, BaseException) for item in results):
        raise plantao.PlantaoUnavailable


async def claim(user_id: str, session_id: str, attempt_id: str, provider: str) -> None:
    """Consume one ticket and fence the previous connection before beginning new negotiation."""
    if provider not in ("openai", "gemini"):
        raise plantao.PlantaoUnavailable
    await _drain("claim", p_user_id=user_id, p_session_id=session_id, p_attempt_id=attempt_id, p_provider=provider)


async def attach(attempt_id: str, call_id: str) -> None:
    """Persist the trusted OpenAI Location ID before releasing SDP. A timely ready beat starts billing."""
    await _rpc("attach", p_attempt_id=attempt_id, p_call_id=_call_id(call_id))


async def activate(attempt_id: str) -> None:
    """Begin Gemini billing after upstream setup, before either side receives media."""
    await _rpc("activate", p_attempt_id=attempt_id)


async def lease(attempt_id: str) -> tuple[float, bool]:
    """Return a conservative local deadline interval. Do not let query latency add free time."""
    start = time.monotonic()
    result = await _rpc("remaining", p_attempt_id=attempt_id)
    seconds = result.get("seconds")
    if type(seconds) not in (int, float) or not 0 <= seconds <= plantao.SESSION_SECONDS:
        raise plantao.PlantaoUnavailable
    return max(0.0, seconds - (time.monotonic() - start)), result.get("renewable") is True


async def remaining(attempt_id: str) -> float:
    return (await lease(attempt_id))[0]


async def close(attempt_id: str) -> None:
    await _drain("close", p_attempt_id=attempt_id)


async def close_session(user_id: str, session_id: str) -> None:
    await _drain("close_session", p_user_id=user_id, p_session_id=session_id)


async def sweep() -> None:
    """Run at startup and regularly on every instance, including when new sales are paused."""
    await _drain("sweep")
