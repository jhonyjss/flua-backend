"""Whether the owner blocked an account (flueai-app spec 2026-12-22-painel-do-dono, "Bloqueio").

The access token stays valid after a block, so every authenticated request asks here. The answer is kept
in memory for a minute: each machine reads the profile once a minute per active account, and a block or
an unblock reaches both machines within that minute.
"""
import asyncio
import logging
from datetime import datetime, timedelta

from app.core import clock
from app.services import supabase_admin as db

logger = logging.getLogger("flueai.account_block")

KEPT_FOR = timedelta(seconds=60)
# An unreadable profile is asked again sooner, but not on every request of a database outage.
RETRY_AFTER = timedelta(seconds=5)
READ_BUDGET_S = 3.0
MAX_KEPT = 10_000

_kept: dict[str, tuple[bool, datetime]] = {}


async def is_blocked(user_id: str) -> bool:
    """Same rule as the site's guard: blocked, or deactivated. An unreadable profile keeps the last answer
    known here and otherwise lets the account in: a database failure must not lock everyone out."""
    now = clock.now()
    blocked, until = _kept.get(user_id, (False, now))
    if now < until:
        return blocked
    try:
        async with asyncio.timeout(READ_BUDGET_S):
            rows = await db.select_many("profiles", {"id": user_id}, select="is_blocked,is_active", limit=1)
        row = rows[0] if rows else {}
        blocked, keep = row.get("is_blocked") is True or row.get("is_active") is False, KEPT_FOR
    except Exception as err:  # noqa: BLE001 — see the docstring: never a reason to refuse
        logger.error("account block unreadable for %s, blocked=%s: %s", user_id, blocked, type(err).__name__)
        keep = RETRY_AFTER
    if len(_kept) >= MAX_KEPT:
        for key in [key for key, (_, end) in _kept.items() if end <= now]:
            del _kept[key]
    _kept[user_id] = (blocked, now + keep)
    return blocked


def reset() -> None:
    """Test helper."""
    _kept.clear()
