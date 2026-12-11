"""The free perks are the person's, not the account's (flueai-app docs/specs/2026-12-11-seguranca-voz-e-contas.md,
ticket A3): the Minutos grátis do Plantão spent and the trial lessons taken are kept by a key of the normalized
e-mail, in free_perks_by_person (flueai migration 20261211_free_registry_by_person). The row has no link to any
account, so it outlives the account's deletion; another account of the same mailbox finds it.

Key: HMAC-SHA256 of the normalized e-mail with PERK_IDENTITY_SECRET (a Fly secret), in hex. Normalized: lower
case; the "+" and what follows it go; in Gmail (and Googlemail, the same mailboxes) the dots go too, and the domain
is gmail.com. OAuth accounts use the e-mail the provider gave (the JWT's `email`).

An account on PERK_EXEMPT_USER_IDS (owner's decision E1, 11/12/2026: the stores' review accounts) is its own person:
its key is the HMAC of "account:<id>", whatever its e-mail.

No secret, or no usable e-mail: no key, and the free perks fail CLOSED (logged, without the e-mail): a guess could
hand free voice time to a person who spent it. Admins and subscribers never read the registry.

The accounts that existed before the registry: `python -m app.services.free_perks backfill`, once, on a Fly machine
(it needs PERK_IDENTITY_SECRET and the service key), after the deploy. Until then each such account folds its own
spending into its person's row the next time it opens a free Plantão or a trial, but another account of the same
mailbox does not see it yet.
"""
import asyncio
import hashlib
import hmac
import logging
import sys

from app.core.config import get_settings
from app.core.http import http_client
from app.services import supabase_admin as db

TABLE = "free_perks_by_person"
USERS_PER_PAGE = 1000
# PostgREST answers at most its max-rows (1,000 on Supabase) per request: the backfill reads the tables page by page.
ROWS_PER_PAGE = 1000
_GMAIL = {"gmail.com", "googlemail.com"}

logger = logging.getLogger(__name__)


class NoPersonKey(Exception):
    """The person's key cannot be made: no PERK_IDENTITY_SECRET, or no usable e-mail."""


def normalize_email(email: str | None) -> str | None:
    """The mailbox behind an e-mail address, or None when there is none to tell."""
    local, at, domain = (email or "").strip().lower().rpartition("@")
    local = local.split("+", 1)[0]
    if domain in _GMAIL:
        local, domain = local.replace(".", ""), "gmail.com"
    if not at or not local or not domain:
        return None
    return f"{local}@{domain}"


def person_key(email: str | None, user_id: str | None) -> str:
    """The person's key in the registry (the account's own on PERK_EXEMPT_USER_IDS). Raises NoPersonKey (logged)."""
    settings = get_settings()
    secret = settings.perk_identity_secret
    account = (user_id or "").strip().lower()
    if secret and account and account in settings.perk_exempt_users:
        return hmac.new(secret.encode(), f"account:{account}".encode(), hashlib.sha256).hexdigest()
    mailbox = normalize_email(email)
    if not secret or not mailbox:
        reason = "no PERK_IDENTITY_SECRET" if not secret else "no usable e-mail"
        logger.warning("free perks: no person key (%s), failing closed", reason)
        raise NoPersonKey(reason)
    return hmac.new(secret.encode(), mailbox.encode(), hashlib.sha256).hexdigest()


async def read(key: str) -> dict:
    """The person's row ({} when they have spent nothing yet). Raises on a read error."""
    return await db.select_one(TABLE, {"person_key": key}) or {}


def plantao_seconds(row: dict) -> int:
    return int(row.get("plantao_free_seconds") or 0)


def trial_lessons(row: dict) -> list[str]:
    lessons = row.get("trial_lesson_ids")
    return [str(lesson) for lesson in lessons] if isinstance(lessons, list) else []


# ── One-off backfill of the accounts that existed before the registry ───────────────────────────────────────────


async def _accounts() -> list[dict]:
    """Every account (id and e-mail), from Supabase Auth's admin API, page by page."""
    settings = get_settings()
    headers = {"apikey": settings.supabase_service_key, "Authorization": f"Bearer {settings.supabase_service_key}"}
    accounts, page = [], 1
    async with http_client(timeout=30.0) as client:
        while True:
            res = await client.get(
                f"{settings.supabase_url}/auth/v1/admin/users",
                params={"page": page, "per_page": USERS_PER_PAGE}, headers=headers,
            )
            res.raise_for_status()
            users = res.json().get("users") or []
            accounts += [{"id": str(user.get("id")), "email": user.get("email")} for user in users]
            if len(users) < USERS_PER_PAGE:
                return accounts
            page += 1


async def _all_rows(table: str, select: str, order: str, in_filters: dict[str, list[str]] | None = None) -> list[dict]:
    """Every row of `table` (or those `in_filters` keeps), page by page in a stable `order`."""
    rows: list[dict] = []
    while True:
        page = await db.select_many(table, {}, select=select, order=order, limit=ROWS_PER_PAGE, offset=len(rows),
                                    in_filters=in_filters)
        rows += page
        if len(page) < ROWS_PER_PAGE:
            return rows


async def backfill() -> dict:
    """Fold every existing account's free Plantão seconds, trial lessons and site free lessons (the free lessons it
    has lesson time for) into its person's row (the merges never lower a row, so running it again changes nothing).
    Accounts without a usable e-mail are skipped. Raises NoPersonKey without the secret, before writing anything.
    Logs counts only, never an e-mail."""
    from app.services.site_lessons import (
        FREE_LESSON_IDS,  # site_lessons imports this module
    )

    person_key("check@secret.invalid", None)  # fails fast without the secret
    accounts = await _accounts()
    trials = await _all_rows("guided_lesson_trials", "user_id,lesson_id", "started_at.asc,lesson_id.asc,user_id.asc")
    spent = await _all_rows("plantao_free_minutes", "user_id,consumed_seconds", "user_id.asc")
    site = await _all_rows("lesson_time_usage", "user_id,lesson_id", "created_at.asc,user_id.asc,lesson_id.asc",
                           in_filters={"lesson_id": sorted(FREE_LESSON_IDS)})

    owner: dict[str, str] = {}  # account id → person key
    skipped = 0
    for account in accounts:
        if normalize_email(account["email"]) or account["id"].lower() in get_settings().perk_exempt_users:
            owner[account["id"]] = person_key(account["email"], account["id"])
        else:
            skipped += 1
    people: dict[str, dict] = {key: {"seconds": 0, "lessons": [], "site": []} for key in owner.values()}
    for row in spent:
        if row["user_id"] in owner:
            people[owner[row["user_id"]]]["seconds"] += int(row.get("consumed_seconds") or 0)
    for row in trials:  # in the order the lessons were taken, across the person's accounts
        if row["user_id"] in owner and row["lesson_id"] not in (taken := people[owner[row["user_id"]]]["lessons"]):
            taken.append(str(row["lesson_id"]))
    for row in site:
        if row["user_id"] in owner and row["lesson_id"] not in (taken := people[owner[row["user_id"]]]["site"]):
            taken.append(str(row["lesson_id"]))
    for key, person in people.items():
        await db.rpc("merge_free_perks", {
            "p_identity": key, "p_plantao_seconds": person["seconds"], "p_trial_lesson_ids": person["lessons"],
        })
        if person["site"]:
            await db.rpc("merge_free_site_lessons", {"p_identity": key, "p_lesson_ids": person["site"]})
    counts = {"accounts": len(accounts), "people": len(people), "skipped": skipped}
    logger.info("free perks backfill: %s", counts)
    return counts


if __name__ == "__main__":
    if sys.argv[1:] != ["backfill"]:
        sys.exit("usage: python -m app.services.free_perks backfill")
    logging.basicConfig(level=logging.INFO)
    print(asyncio.run(backfill()))
