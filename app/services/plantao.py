"""Plantão com a Flua (app only; spec flueai-app docs/specs/2026-12-08-plantao-com-a-flua.md).

A voice conversation with Flua on a topic the learner picks. For subscribers (Starter and Pro), who
spend the month's pool of Flua minutes (voice_minutes), and for accounts without a subscription
while they have the "Minutos grátis do Plantão": FREE_SECONDS, once per account, kept in the
plantao_free_minutes table (flueai migration 20261208_plantao). No row = nothing spent.

Failure policy, as guided_access:
- An unreadable subscription fails OPEN (treated as a subscriber): an infra hiccup never locks a
  paying learner out.
- Unreadable free minutes for a known non-subscriber is an error (PlantaoUnavailable), never a guess.
"""
import logging
from dataclasses import dataclass
from typing import Literal

from app.core.config import get_settings
from app.core.http import http_client
from app.services import supabase_admin as db
from app.services import voice_minutes
from app.services.conversation_credits import is_admin
from app.services.user_data import get_subscription

FREE_SECONDS = 2 * 60
MODERATION_MODEL = "omni-moderation-latest"
MODERATION_TIMEOUT_S = 5.0

_FREE_TABLE = "plantao_free_minutes"
UNAVAILABLE = {"code": "plantao_unavailable", "message": "Não foi possível abrir o Plantão agora. Tente de novo."}

logger = logging.getLogger(__name__)


class PlantaoUnavailable(Exception):
    """The account's free minutes could not be read."""


@dataclass(frozen=True)
class Context:
    destination: str
    free_seconds_remaining: int | None
    month_seconds_remaining: int | None


async def _is_subscriber(user_id: str) -> bool:
    try:
        return (await get_subscription(user_id)).isSubscribed
    except Exception:
        return True  # fail open, as the other budgets do


async def free_seconds_remaining(user_id: str) -> int:
    try:
        row = await db.select_one(_FREE_TABLE, {"user_id": user_id})
    except Exception as err:
        raise PlantaoUnavailable from err
    consumed = int((row or {}).get("consumed_seconds") or 0)
    return max(0, FREE_SECONDS - consumed)


async def get_context(user_id: str) -> Context:
    if await is_admin(user_id):
        return Context("form", None, None)
    if await _is_subscriber(user_id):
        month = await voice_minutes.get_status(user_id)
        return Context("form", None, month["remainingSeconds"] if month["applies"] else None)
    free = await free_seconds_remaining(user_id)
    return Context("form" if free > 0 else "plans", free, None)


async def refusal(user_id: str) -> Literal["month_spent", "free_spent"] | None:
    """Why this account may not start a Plantão now, or None. Raises PlantaoUnavailable."""
    if await is_admin(user_id):
        return None
    if await _is_subscriber(user_id):
        return "month_spent" if (await voice_minutes.get_status(user_id))["expired"] else None
    return "free_spent" if await free_seconds_remaining(user_id) <= 0 else None


async def topic_is_improper(topic: str) -> bool:
    """OpenAI's moderation of the learner's topic, before a session opens on it. Fails OPEN (logged): the
    voice model keeps its own safety, and a moderation outage should not close the Plantão."""
    settings = get_settings()
    try:
        async with http_client(timeout=MODERATION_TIMEOUT_S) as client:
            res = await client.post(
                "https://api.openai.com/v1/moderations",
                json={"model": MODERATION_MODEL, "input": topic},
                headers={"Authorization": f"Bearer {settings.openai_api_key}"},
            )
        res.raise_for_status()
        return bool(res.json()["results"][0]["flagged"])
    except Exception as err:
        logger.warning("plantao: topic moderation unavailable, letting it through (%s)", type(err).__name__)
        return False
