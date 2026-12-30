"""One language per subscription (flueai-app docs/adr/0008-um-idioma-por-assinatura.md, ticket 10 of the Spanish course).

The language of a plan is the course of the account (profiles.target_language). The database decides what a live plan is
and counts the switches, one every 12 months (flueai migration 20261230000100_subscription_language.sql). A refusal
happens only where something begins: the change of course, a voice session, a challenge. Never at the end of a Plantão,
its summary, the history or a progress result: the app drops for good a result that comes back 409 or 422.
SUBSCRIPTION_LANGUAGE_LOCK_ENABLED off: no function is called and everything is as before.
"""
import asyncio
import logging

import httpx
from fastapi import HTTPException

from app.core.config import get_settings
from app.schemas.users import PlanLanguage
from app.services import supabase_admin as db

logger = logging.getLogger(__name__)

LOCKED = "subscription_language_locked"
# The app gives up on a voice session after 15 s, so a slow answer counts as none.
TIMEOUT_S = 4.0
_PRIVATE = {"Cache-Control": "private, no-store"}
_MESSAGES = {"en": "Seu plano é de inglês.", "es": "Seu plano é de espanhol.", "pt": "Your plan is for Portuguese."}


def enabled() -> bool:
    return get_settings().subscription_language_lock_enabled


async def _call(function: str, params: dict) -> dict:
    try:
        state = await asyncio.wait_for(db.rpc(function, params), TIMEOUT_S)
    except (HTTPException, httpx.HTTPError, ValueError, TimeoutError) as err:
        # The database's own message never goes in a public response.
        logger.warning("plan language unreadable: %s", type(err).__name__)
        raise HTTPException(503, "Plan language unavailable", headers=_PRIVATE) from err
    if state is None:
        raise HTTPException(404, "Perfil não encontrado")
    if not isinstance(state, dict) or state.get("language") not in _MESSAGES or type(state.get("locked")) is not bool:
        raise HTTPException(503, "Plan language unavailable", headers=_PRIVATE)
    return state


async def _state(user_id: str) -> dict:
    return await _call("subscription_language_state", {"p_user_id": user_id})


def _refusal(state: dict, requested: str, status: int) -> HTTPException:
    return HTTPException(status, {
        "code": LOCKED, "message": _MESSAGES[state["language"]], "language": state["language"],
        "requestedLanguage": requested, "changesLeft": state["changesLeft"], "nextChangeAt": state["nextChangeAt"],
    }, headers=_PRIVATE)


def _view(state: dict) -> PlanLanguage:
    return PlanLanguage(
        language=state["language"], languageLocked=state["locked"],
        languageChangesLeft=state["changesLeft"], languageNextChangeAt=state["nextChangeAt"],
    )


async def read(user_id: str) -> PlanLanguage:
    return _view(await _state(user_id)) if enabled() else PlanLanguage()


async def require(user_id: str, language: str, *, status: int = 403) -> None:
    """Refuses what begins in another language than the live plan's."""
    if not enabled():
        return
    state = await _state(user_id)
    if state["locked"] and state["language"] != language:
        raise _refusal(state, language, status)


async def require_for_lesson(user_id: str, language: str) -> None:
    """As every other check of a lesson by voice, an unreadable plan passes (`_call` logs it)."""
    try:
        await require(user_id, language)
    except HTTPException as err:
        if err.status_code == 403:
            raise


async def refused_by_database(user_id: str, requested: str, err: HTTPException) -> HTTPException:
    """The database's own lock (20261230000200_subscription_language_enforce.sql) refused the write: the plan arrived
    after `require`, or this server has the lock off. Any other error comes back as it is."""
    if LOCKED not in str(err.detail):
        return err
    return _refusal(await _state(user_id), requested, 409)


async def switch(user_id: str, language: str) -> PlanLanguage:
    state = await _call("switch_subscription_language", {"p_user_id": user_id, "p_language": language})
    if state.get("switched") is not True:
        raise _refusal(state, language, 409)
    return _view(state)
