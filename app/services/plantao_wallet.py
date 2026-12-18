"""Plantão-only wallet v1. PostgreSQL owns eligibility, allocation order, session clock and releases.

The person key and verified e-mail come from the authenticated session. An opaque API ticket is
handed to the device only after the same server attempt records a successful issuance.
"""
import logging
from datetime import datetime
from uuid import uuid4

from fastapi import HTTPException

from app.core import clock
from app.core.auth import AuthUser
from app.core.config import get_settings
from app.schemas.plantao import PlantaoHeartbeat
from app.schemas.realtime import PlantaoSession, RealtimeSessionRequest
from app.services import free_perks, plantao, plantao_ticket
from app.services import supabase_admin as db

logger = logging.getLogger(__name__)

PRIVATE = {"Cache-Control": "private, no-store"}
BUSY = {"code": "plantao_session_busy", "message": "Aguarde o fim do Plantão em andamento."}
SPENT = {"code": "plantao_free_minutes_exhausted", "message": "Seu saldo do Plantão acabou."}
MONTH_SPENT = {"code": "voice_minutes_exhausted", "message": "Seus minutos deste mês acabaram."}
CLOSED = {"code": "plantao_session_closed", "message": "Este Plantão terminou. Comece outro."}


def _launch() -> datetime | None:
    try:
        date = datetime.fromisoformat(get_settings().plantao_wallet_launch_at)
        return date if date.tzinfo and date <= clock.now() else None
    except (ValueError, TypeError):
        return None


def enabled() -> bool:
    return get_settings().plantao_wallet_enabled and _launch() is not None and plantao_ticket.configured()


def connection_window(req: RealtimeSessionRequest, balance_seconds: int | None) -> int | None:
    """Allow 30 s at most to negotiate media, inside the 60 s ready lease. Admins have no hold."""
    if req.mode == "plantao" and req.plantao.walletVersion == 1 and balance_seconds is not None:
        return min(30, balance_seconds)
    return None


async def _rpc(user: AuthUser, *, action: str | None = None, **params) -> dict:
    # Allow already issued sessions to settle when new entries have been switched off.
    launch = _launch()
    if not launch or (action not in ("finish", "cancel", "beat") and not enabled()):
        raise plantao.PlantaoUnavailable
    try:
        result = await db.rpc("plantao_wallet_session" if action else "plantao_wallet_balance", {
            "p_user_id": user.id, "p_identity": free_perks.person_key(user.email, user.id),
            "p_email": user.email, "p_launch_at": launch.isoformat(),
            **({"p_action": action} if action else {}), **params,
        })
    except Exception as exc:
        logger.warning("plantao wallet unavailable (%s)", type(exc).__name__)
        raise plantao.PlantaoUnavailable from exc
    if not isinstance(result, dict):
        raise plantao.PlantaoUnavailable
    return result


async def balance(user: AuthUser) -> dict:
    raw = await _rpc(user)
    amounts = ("welcomeSeconds", "monthlySeconds", "monthlyLimit", "freeSeconds",
               "paidSeconds", "bonusSeconds", "availableSeconds")
    flags = ("activeSession", "unlimited")
    if (any(type(raw.get(k)) is not int or raw[k] < 0 for k in amounts)
            or any(type(raw.get(k)) is not bool for k in flags)
            or raw["welcomeSeconds"] not in (120, 300) or raw["freeSeconds"] > raw["welcomeSeconds"]
            or raw["monthlySeconds"] > raw["monthlyLimit"] or raw["monthlyLimit"] not in (0, 3600, 7200)
            or raw["availableSeconds"] != sum(raw[k] for k in ("freeSeconds", "paidSeconds", "bonusSeconds",
                                                              "monthlySeconds"))):
        raise plantao.PlantaoUnavailable
    return {k: raw[k] for k in (*amounts, *flags)}


async def context(user: AuthUser, target: str = "en") -> plantao.Context:
    state = await balance(user)
    if state["unlimited"]:
        return await plantao.context_with_history(user.id, "form", None, None, target)
    monthly = state["monthlySeconds"] if state["monthlyLimit"] else None
    return await plantao.context_with_history(
        user.id, "form" if state["availableSeconds"] else "plans",
        state["availableSeconds"] - (monthly or 0), monthly, target,
    )


async def reserve(user: AuthUser, form: PlantaoSession) -> plantao.Budget:
    attempt_id = str(uuid4())
    result = await _rpc(user, action="reserve", p_session_id=str(form.sessionId), p_attempt_id=attempt_id,
                        p_resume=form.resume or form.openaiOnly)
    status = result.get("status")
    if status == "busy":
        raise HTTPException(409, BUSY, headers=PRIVATE)
    if status == "closed":
        raise HTTPException(409, CLOSED, headers=PRIVATE)
    if status == "spent":
        raise HTTPException(403, SPENT, headers=PRIVATE)
    if status == "month_spent":
        raise HTTPException(403, MONTH_SPENT, headers=PRIVATE)
    seconds = result.get("seconds")
    if status != "reserved" or type(seconds) is not int or not 0 < seconds <= plantao.SESSION_SECONDS:
        raise plantao.PlantaoUnavailable
    return plantao.Budget("wallet", seconds, attempt_id=attempt_id)


async def complete_mint(user: AuthUser, form: PlantaoSession, budget: plantao.Budget, *, success: bool) -> None:
    result = await _rpc(user, action="issue" if success else "cancel",
                        p_session_id=str(form.sessionId), p_attempt_id=budget.attempt_id)
    if result.get("status") != ("issued" if success else "cancelled"):
        raise plantao.PlantaoUnavailable


async def time(user: AuthUser, session_id: str, beat: PlantaoHeartbeat | None = None) -> dict:
    params = {} if beat is None else {
        "p_heartbeat_id": beat.heartbeatId, "p_delta": min(beat.deltaSeconds, 90), "p_connected": beat.connected,
    }
    result = await _rpc(user, action="finish" if beat is None else "beat", p_session_id=session_id, **params)
    if result.get("status") == "busy":
        raise HTTPException(409, BUSY, headers=PRIVATE)
    if result.get("status") == "missing":
        raise HTTPException(409, CLOSED, headers=PRIVATE)
    remaining, used, reason = (result.get(k) for k in ("remainingSeconds", "consumedSeconds", "limitedBy"))
    if (result.get("status") != "time" or reason not in ("month", "session", "free")
            or type(remaining) is not int or type(used) is not int or min(remaining, used) < 0
            or remaining + used > plantao.SESSION_SECONDS
            or type(result.get("counted")) is not bool or type(result.get("markDay")) is not bool):
        raise plantao.PlantaoUnavailable
    if result["counted"]:
        await plantao._trace_beat(user.id, session_id, used)
    return {
        "limitSeconds": plantao.SESSION_SECONDS, "consumedSeconds": used, "remainingSeconds": remaining,
        "limitedBy": reason, "expired": remaining == 0, "expiredReason": reason if not remaining else None,
        "isUnlimited": False, "streak": await plantao._mark_study_day(user.id) if result["markDay"] else None,
    }
