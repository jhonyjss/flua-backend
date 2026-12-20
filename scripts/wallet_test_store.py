"""Test Store only. Never mounted by the production API or used for store acceptance."""
import re
from datetime import datetime

import httpx
from fastapi import HTTPException

from app.services import plantao_purchases

SKUS = ("flueai_plantao_20", "flueai_plantao_60")


def check_key(key: str):
    if not re.fullmatch(r"test_[A-Za-z0-9]{15,80}", key):
        raise ValueError("Expected a public Test Store SDK key")


def verified_events(subscriber, owner):
    if not isinstance(subscriber, dict) or subscriber.get("original_app_user_id") != owner:
        raise ValueError("Unexpected Test Store learner")
    purchases = subscriber.get("non_subscriptions")
    if not isinstance(purchases, dict):
        raise TypeError("Invalid Test Store response")
    for sku in SKUS:
        items = purchases.get(sku, [])
        if not isinstance(items, list):
            raise TypeError("Invalid transaction list")
        for item in items:
            if not isinstance(item, dict) or item.get("store") != "test_store" or item.get("is_sandbox") is not True:
                continue
            quantity = item.get("quantity", 1)
            if type(quantity) is not int or quantity != 1:
                raise ValueError("Expected a single pack")
            tx = item.get("id")
            if not isinstance(tx, str) or not tx or tx != tx.strip() or len(tx) > 501:
                raise ValueError("Missing Test Store transaction")
            # The disposable SQL fixture has two store slots. Use its iOS fixture with an
            # explicit synthetic namespace. This is NOT a verified Apple transaction.
            date = datetime.fromisoformat(item.get("refunded_at") or item["purchase_date"])
            if date.tzinfo is None or date.timestamp() <= 0:
                raise ValueError("Invalid timestamp")
            yield {
                "store": "APP_STORE", "app_id": "ios-test", "app_user_id": owner,
                "environment": "SANDBOX", "product_id": sku, "transaction_id": "TEST_STORE:" + tx,
                "event_timestamp_ms": int(date.timestamp() * 1000),
                "type": "CANCELLATION" if item.get("refunded_at") else "NON_RENEWING_PURCHASE",
            }


async def refresh_test_store(cfg, owner, key):
    check_key(key)
    if (cfg is not plantao_purchases.get_settings() or cfg.app_env != "staging" or cfg.plantao_packs_environment != "SANDBOX"
            or cfg.supabase_url or cfg.supabase_service_key
            or cfg.plantao_packs_app_ids != "APP_STORE:ios-test,PLAY_STORE:android-test"):
        raise RuntimeError("Disposable database required")
    try:
        async with httpx.AsyncClient(timeout=6, trust_env=False) as client:
            result = await client.get(
                f"https://api.revenuecat.com/v1/subscribers/{owner}",
                headers={"Authorization": f"Bearer {key}", "X-Is-Sandbox": "true"},
            )
            result.raise_for_status()
            events = list(verified_events(result.json()["subscriber"], owner))
    except (ValueError, KeyError, TypeError, httpx.HTTPError):
        raise HTTPException(503, "Could not verify Test Store account") from None
    for event in sorted(events, key=lambda event: event["event_timestamp_ms"]):
        await plantao_purchases.process_purchase(event)
