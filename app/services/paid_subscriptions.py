"""Store subscription purchases that were charged, one server-written row per store transaction in app_events.

The app's own `purchase_result` is a signal from the device: it has no sandbox flag, its price is the list
price, and a purchase approved later never sends it. This record comes only from RevenueCat's authenticated
webhook. Nothing here is sent to Google.

Each row says what the evidence supports, in `status`:
  - first_known: a charge, with no earlier subscription in RevenueCat's record of this customer. It is not proof
    of a first payment ever: RevenueCat does not document that the record is complete.
  - indeterminate: a purchase that one missing or ambiguous fact (`reason`) keeps from being called a first.
An account can have several rows, in any order of arrival. The reader decides per account, by purchase date
(flueai supabase/reports/paid_subscriptions.sql), so order and concurrency of deliveries do not matter here.

Delivery is best effort (five retries in about 80 minutes), so a row can be missing. The same report lists the
active store plans without one. An event left out for a missing fact is logged with RevenueCat's event id.
"""
import logging
from datetime import UTC, datetime
from math import isfinite
from uuid import UUID, uuid5

import httpx
from fastapi import HTTPException

from app.core.config import get_settings
from app.services import app_events, revenuecat
from app.services import supabase_admin as db

logger = logging.getLogger(__name__)

# Never change it: another namespace would record every transaction a second time.
_NAMESPACE = UUID("3d1c0b52-5a0e-4c8e-9f57-2b6f0c6a9d14")
_PLATFORM = {"APP_STORE": "ios", "PLAY_STORE": "android"}
_PAID_PERIODS = ("NORMAL", "INTRO", "PREPAID")


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _when(ms: object) -> datetime | None:
    try:
        return datetime.fromtimestamp(ms / 1000, UTC) if type(ms) is int and ms > 0 else None
    except (ValueError, OverflowError, OSError):
        return None


def _missing(event: dict) -> str | None:
    """The fact without which an event that may be a purchase cannot be told from a test or a renewal."""
    if event.get("type") not in ("INITIAL_PURCHASE", "RENEWAL") or event.get("environment") == "SANDBOX":
        return None
    if event.get("environment") != "PRODUCTION":
        return "environment"
    if not _text(event.get("store")):
        return "store"
    if event["type"] == "RENEWAL" and not isinstance(event.get("is_trial_conversion"), bool):
        return "is_trial_conversion"
    return None


def _is_purchase(event: dict) -> bool:
    """A subscription bought in a store in production, or a trial that became paid. Known to be free: no."""
    started = event.get("type") == "INITIAL_PURCHASE"
    converted = event.get("type") == "RENEWAL" and event.get("is_trial_conversion") is True
    price = event.get("price_in_purchased_currency")
    return ((started or converted)
            and get_settings().app_env == "production" and event.get("environment") == "PRODUCTION"
            and event.get("store") in _PLATFORM and not event.get("is_family_share")
            and event.get("period_type") not in ("TRIAL", "PROMOTIONAL")
            and not (type(price) in (int, float) and price == 0))


def _owner(event: dict) -> tuple[str | None, bool]:
    """The account that bought, and whether it is the only account RevenueCat ever saw on this customer."""
    aliases = event.get("aliases")
    ids = [event.get("app_user_id"), event.get("original_app_user_id"), *(aliases if isinstance(aliases, list) else [])]
    accounts = list(dict.fromkeys(i.lower() for i in ids if revenuecat.is_account_id(i)))
    only = len(accounts) == 1 and isinstance(aliases, list)
    if revenuecat.is_account_id(ids[0]) or only:
        return (accounts[0], only)
    return (None, False)


def _began(subscription: object) -> datetime | None:
    value = subscription.get("original_purchase_date") if isinstance(subscription, dict) else None
    try:
        began = datetime.fromisoformat(value) if _text(value) else None
    except ValueError:
        return None
    return began if began and began.tzinfo else None


def _earlier(subscriber: dict, product: str, bought: datetime) -> str | None:
    """None when RevenueCat's record shows this purchase as the beginning of this product and no other real
    subscription at or before it. `original_purchase_date` is the first recorded purchase of a product, charged
    or not, so an earlier date proves neither a payment nor its absence."""
    subscriptions = subscriber.get("subscriptions")
    if not isinstance(subscriptions, dict):
        return "not_on_record"
    bought = bought.replace(microsecond=0)  # RevenueCat's customer record has whole seconds
    product = product.split(":")[0]  # Google Play: <subscription>:<base plan>
    found = False  # this purchase is on the record
    for key, subscription in subscriptions.items():
        if isinstance(subscription, dict) and subscription.get("is_sandbox") is True:
            continue
        began = _began(subscription)
        if began is None or subscription.get("is_sandbox") is not False:
            return "history"
        if key.split(":")[0] == product:
            if began != bought:
                return "history"
            found = True
        elif began <= bought:
            return "history"
    return None if found else "not_on_record"


def _priced(event: dict) -> bool:
    price = event.get("price_in_purchased_currency")
    return type(price) in (int, float) and isfinite(price) and price >= 0 and _text(event.get("currency")) is not None


async def _doubt(event: dict, user_id: str, only_account: bool) -> str | None:
    """Why this purchase cannot be called a first, or None. RevenueCat is asked only when the event is complete."""
    bought = _when(event.get("purchased_at_ms"))
    product, transaction = _text(event.get("product_id")), _text(event.get("transaction_id"))
    if bought is None:
        return "date"  # first: the report must know that this purchase may be the oldest one
    if not _priced(event):
        return "price"
    if event.get("period_type") not in _PAID_PERIODS:
        return "period"
    if product is None:
        return "product"
    if transaction is None:
        return "transaction"
    if not only_account:
        return "identity"
    if event["type"] == "RENEWAL":
        return "trial"  # nothing in the event proves that only the trial came before
    if event.get("original_transaction_id") != transaction:
        return "history"
    return _earlier(await revenuecat.fetch_subscriber(user_id), product, bought)


async def record(event: dict) -> None:
    """After webhook authentication only. A failure answers 502 and RevenueCat delivers again."""
    transaction, provider_id = _text(event.get("transaction_id")), _text(event.get("id"))
    user_id, only_account = _owner(event)
    missing = _missing(event)
    if missing is None:
        if not _is_purchase(event):
            return
        missing = "account" if user_id is None else None if transaction or provider_id else "identifier"
    if missing or user_id is None:
        logger.warning("store purchase not recorded: no %s, event %s", missing, provider_id)
        return
    try:
        doubt = await _doubt(event, user_id, only_account)
        params: dict = {
            "status": "indeterminate" if doubt else "first_known", "reason": doubt,
            "product": (_text(event.get("product_id")) or "")[:120],
            "trial_conversion": event["type"] == "RENEWAL", "provider_event_id": (provider_id or "")[:120],
        }
        if _priced(event):
            params |= {"value": event["price_in_purchased_currency"], "currency": event["currency"][:3]}
        bought = _when(event.get("purchased_at_ms")) or _when(event.get("event_timestamp_ms")) or datetime.now(UTC)
        # A retry reuses the event id, and two events can name one transaction.
        key = f"{event['store']}:{transaction}" if transaction else f"event:{provider_id}"
        await db.upsert(app_events.TABLE, {
            "event_id": str(uuid5(_NAMESPACE, key)),
            "user_id": user_id, "name": app_events.SUBSCRIPTION_PURCHASE, "occurred_at": bought.isoformat(),
            "client": _PLATFORM[event["store"]], "app_version": "", "params": params,
        }, on_conflict="event_id", ignore_duplicates=True)
    except (HTTPException, httpx.HTTPError) as error:
        # Which service and its status. The rest of the detail is the database's text and can hold an account id.
        cause = str(error.detail).split(":")[0] if isinstance(error, HTTPException) else type(error).__name__
        logger.warning("store purchase not recorded: %s, event %s", cause, provider_id)
        raise HTTPException(502, "Purchase record unavailable") from None
