"""In-app purchases through RevenueCat (App Store and Google Play).

The app identifies the buyer to RevenueCat with the Supabase user id (Purchases.logIn), so RevenueCat's
app_user_id is our user id. Whenever something changes — a webhook, or the app right after a purchase —
we read the customer's current state from RevenueCat's API (GET /v1/subscribers, the handling RevenueCat
recommends over interpreting each event) and keep it in app_store_subscriptions, one row per account.
get_subscription (user_data) joins that row with Stripe, so a plan bought in the app counts on the site
and vice versa.

Entitlements configured in RevenueCat: "starter" and "pro" (the site's plans). Product ids carry the
period, e.g. flueai_pro_monthly / flueai_pro_yearly.
"""
import logging
import re
from datetime import UTC, datetime
from urllib.parse import quote

import httpx
from fastapi import HTTPException

from app.core.config import get_settings
from app.core.http import http_client
from app.schemas.users import SubscriptionInfo
from app.services import supabase_admin as db

logger = logging.getLogger(__name__)

API = "https://api.revenuecat.com/v1"
TABLE = "app_store_subscriptions"
PLAN_RANK = {"starter": 1, "pro": 2, "premium": 3}
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)


def is_account_id(app_user_id: str | None) -> bool:
    """Our users are Supabase UUIDs; RevenueCat's anonymous ids ($RCAnonymousID:…) are not ours."""
    return isinstance(app_user_id, str) and _UUID.fullmatch(app_user_id) is not None


def _parse(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        result = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        raise _unverified() from None
    if result.tzinfo is None:
        raise _unverified()
    return result


def _live_until(entitlement: dict) -> datetime | None | bool:
    """When access ends: a date, None for lifetime, or False when it already ended."""
    if "expires_date" not in entitlement:
        raise _unverified()
    expires = _parse(entitlement["expires_date"])
    grace = _parse(entitlement.get("grace_period_expires_date"))
    if expires is None:
        return None
    end = max(expires, grace) if grace else expires
    return end if end > datetime.now(UTC) else False


def _sandbox() -> bool:
    # Do not infer the subscription environment from the optional pack sales switches.
    return get_settings().app_env != "production"


def _unverified() -> HTTPException:
    return HTTPException(502, "Subscription state unavailable", headers={"Cache-Control": "private, no-store"})


def state_from_subscriber(subscriber: dict, *, for_sync: bool = False, reviewer: bool = False) -> dict:
    """Rank only subscriptions from this environment, even for a mixed RevenueCat customer.

    `reviewer`: one of the stores' review accounts. Apple and Google review the production app with sandbox
    purchases, so there a sandbox subscription counts too. A missing or odd flag still counts for no one.
    """
    best: tuple[int, str, dict, datetime | None] | None = None
    entitlements = subscriber.get("entitlements")
    subscriptions = subscriber.get("subscriptions")
    if not isinstance(entitlements, dict) or (for_sync and not isinstance(subscriptions, dict)):
        raise _unverified()
    if not isinstance(subscriptions, dict):
        subscriptions = {}
    ambiguous = False
    for name, entitlement in (entitlements or {}).items():
        if name not in PLAN_RANK:
            continue
        if not isinstance(entitlement, dict):
            raise _unverified()
        product = entitlement.get("product_identifier")
        if not isinstance(product, str) or not product:
            raise _unverified()
        if product.startswith("flueai_plantao_"):
            continue
        until = _live_until(entitlement)
        if until is False:
            continue
        sub = subscriptions.get(product)
        if not isinstance(sub, dict) or not (
                sub.get("is_sandbox") is _sandbox() or (reviewer and sub.get("is_sandbox") is True)):
            ambiguous = True
            continue
        if sub.get("refunded_at"):
            continue
        # A stale entitlement must never extend a shorter or expired store period.
        store_until = _live_until(sub)
        if store_until is False or (store_until is None) != (until is None):
            raise _unverified()
        if store_until is not None and until is not None:
            until = min(until, store_until)
        rank = PLAN_RANK[name]
        if best is None or rank > best[0]:
            best = (rank, name, entitlement, until)
    # A foreign or unverified active plan alone is not proof that the stored plan expired.
    if for_sync and best is None and ambiguous:
        raise _unverified()
    if best is None:
        return {"entitlement": None, "product_id": None, "store": None, "period_type": None,
                "expires_at": None, "will_renew": False, "billing_issue": False}
    _, name, entitlement, until = best
    product = entitlement.get("product_identifier")
    sub = subscriptions[product]
    return {
        "entitlement": name,
        "product_id": product,
        "store": sub.get("store"),
        "period_type": sub.get("period_type"),
        "expires_at": until.isoformat() if until else None,
        "will_renew": not sub.get("unsubscribe_detected_at"),
        "billing_issue": bool(sub.get("billing_issues_detected_at")),
    }


def subscription_info(row: dict | None) -> SubscriptionInfo:
    """The row as SubscriptionInfo, the shape the site and the app already read."""
    if not row or not row.get("entitlement") or str(row.get("product_id") or "").startswith("flueai_plantao_"):
        return SubscriptionInfo()
    expires = _parse(row.get("expires_at"))
    active = expires is None or expires > datetime.now(UTC)
    if not active:
        return SubscriptionInfo(source=row.get("store"))
    product = (row.get("product_id") or "").lower()
    period = "yearly" if ("year" in product or "annual" in product) else "monthly"
    status = "past_due" if row.get("billing_issue") else "trialing" if row.get("period_type") == "trial" else "active"
    return SubscriptionInfo(
        isSubscribed=True,
        planLevel=f"{row['entitlement']}_{period}",
        planName=row.get("product_id"),
        status=status,
        cancelAtPeriodEnd=not row.get("will_renew", True),
        currentPeriodEnd=row.get("expires_at"),
        source=row.get("store"),
    )


async def fetch_subscriber(user_id: str) -> dict:
    settings = get_settings()
    if not settings.revenuecat_secret_key:
        raise HTTPException(503, "RevenueCat is not configured")
    async with http_client(timeout=15.0) as client:
        res = await client.get(
            f"{API}/subscribers/{quote(user_id, safe='')}",
            headers={"Authorization": f"Bearer {settings.revenuecat_secret_key}"},
        )
    # 201: the lookup created the customer (an account that never opened the app); same body.
    if res.status_code not in (200, 201):
        raise HTTPException(502, f"RevenueCat error {res.status_code}")
    try:
        body = res.json()
    except ValueError:
        raise _unverified() from None
    if not isinstance(body, dict) or not isinstance(body.get("subscriber"), dict):
        raise _unverified()
    return body["subscriber"]


async def sync(user_id: str, event_id: str | None = None, *, former_owner: bool = False) -> SubscriptionInfo:
    """Reads the customer's state from RevenueCat and keeps it; idempotent."""
    try:
        reviewer = user_id.lower() in get_settings().perk_exempt_users
        state = state_from_subscriber(await fetch_subscriber(user_id), for_sync=True, reviewer=reviewer)
        row = {"user_id": user_id, **state, "last_event_id": event_id, "updated_at": datetime.now(UTC).isoformat()}
        info = subscription_info(row)
        if former_owner:
            # A transfer may mention an old, deleted account. Never create a new row for it.
            await db.update(TABLE, {"user_id": user_id}, row)
        else:
            await db.upsert(TABLE, row, on_conflict="user_id")
        return info
    except (HTTPException, httpx.HTTPError, ValueError):
        raise _unverified() from None


async def stored(user_id: str, *, require_status: bool = False) -> SubscriptionInfo:
    """The kept state; an unreadable table counts as no store purchase, so Stripe still answers."""
    try:
        return subscription_info(await db.select_one(TABLE, {"user_id": user_id}))
    except (HTTPException, httpx.HTTPError, ValueError):
        if require_status:
            raise
        logger.warning("app_store_subscriptions unreadable")
        return SubscriptionInfo()


async def delete_customer(user_id: str) -> None:
    """Removes the customer from RevenueCat when the account is deleted (their purchase history)."""
    settings = get_settings()
    if not settings.revenuecat_secret_key:
        return
    async with http_client(timeout=15.0) as client:
        await client.delete(
            f"{API}/subscribers/{quote(user_id, safe='')}",
            headers={"Authorization": f"Bearer {settings.revenuecat_secret_key}"},
        )


def event_user_ids(event: dict) -> list[str]:
    """Refresh both sides of transfers. The provider decides who still holds a plan."""
    if event.get("type") == "TEST":
        return []
    transfer = event.get("type") == "TRANSFER"
    # Some transfers omit environment. Only refresh authoritative per-customer data.
    review_only = False
    if not (transfer and "environment" not in event):
        if event.get("environment") != ("SANDBOX" if _sandbox() else "PRODUCTION"):
            if event.get("environment") != "SANDBOX":
                return []
            # The stores review the production app with sandbox purchases, whose months last minutes.
            review_only = True
    if transfer:
        before, after = event.get("transferred_from"), event.get("transferred_to")
        if not isinstance(before, list) or not isinstance(after, list):
            raise HTTPException(400, "Invalid transfer")
        ids = [*before, *after]
    else:
        ids = [event.get("app_user_id")]
    exempt = get_settings().perk_exempt_users
    return list(dict.fromkeys(i for i in ids if is_account_id(i) and (not review_only or i.lower() in exempt)))
