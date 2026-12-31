"""Server-owned consumables, separate from RevenueCat subscription entitlements and analytics."""
import hashlib
import logging
import random
from typing import Annotated
from uuid import UUID

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.core.auth import AuthUser
from app.core.config import get_settings
from app.services import plantao, plantao_wallet, revenuecat
from app.services import supabase_admin as db
from app.services.battle_catalog import catalog
from app.services.plantao_portuguese import PORTUGUESE_PROMPTS, portuguese_cards
from app.services.plantao_spanish import SPANISH_PROMPTS, spanish_cards

logger = logging.getLogger(__name__)
PACKS = {"flueai_plantao_20": 1200, "flueai_plantao_60": 3600, "flueai_plantao_120": 7200}
EVENTS = ("NON_RENEWING_PURCHASE", "CANCELLATION", "REFUND_REVERSED")
_rng = random.SystemRandom()


class ChallengeAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    answers: list[Annotated[int, Field(strict=True, ge=0, le=2)]] = Field(min_length=5, max_length=5)


def _apps() -> dict[str, str]:
    """Only a complete, unambiguous mapping can advertise or settle a pack."""
    apps: dict[str, str] = {}
    for entry in get_settings().plantao_packs_app_ids.split(","):
        store, _, app_id = entry.strip().partition(":")
        if (store not in ("APP_STORE", "PLAY_STORE") or store in apps
                or not app_id or ":" in app_id or any(c.isspace() for c in app_id)
                or app_id in apps.values()):
            return {}
        apps[store] = app_id
    return apps if len(apps) == 2 else {}


def _store_environment_matches() -> bool:
    cfg = get_settings()
    return cfg.app_env == "test" or (cfg.app_env, cfg.plantao_packs_environment) in {
        ("staging", "SANDBOX"), ("production", "PRODUCTION"),
    }


def _unavailable() -> HTTPException:
    # Never include a provider payload, account or PostgreSQL diagnostics in a public response.
    return HTTPException(503, "Plantão wallet unavailable", headers={"Cache-Control": "private, no-store"})


async def _call(name: str, params: dict) -> dict:
    try:
        result = await db.rpc(name, params)
    except (HTTPException, httpx.HTTPError, ValueError) as exc:
        raise _unavailable() from exc
    if not isinstance(result, dict) or not result:
        raise _unavailable()
    return result


def _purchase_owner(event: dict) -> str:
    """RevenueCat's last active ID may be anonymous. Only one distinct account may own a grant."""
    aliases = event.get("aliases", [])
    if not isinstance(aliases, list) or any(not isinstance(value, str) for value in aliases):
        raise _unavailable()
    ids = (event.get("app_user_id"), event.get("original_app_user_id"), *aliases)
    if any(value is not None and not isinstance(value, str) for value in ids):
        raise _unavailable()
    owners = {value.lower() for value in ids if value and len(value) == 36 and revenuecat.is_account_id(value)}
    if len(owners) != 1:
        # Withhold credit and request redelivery while the store identity is reconciled.
        logger.warning("Plantão purchase requires reconciliation: %s", "ambiguous" if owners else "unidentified")
        raise _unavailable()
    return owners.pop()


async def process_purchase(event: dict) -> bool:
    """After webhook authentication only. True means the notification is not a subscription.

    Always reconcile previously sold SKUs, including late refunds, when new sales are paused.
    Neither a restore nor an alias is an independent store transaction.
    """
    sku = event.get("product_id")
    kind = event.get("type")
    if not isinstance(sku, str) or not sku.startswith("flueai_plantao_"):
        return False
    if sku not in PACKS or kind not in EVENTS:
        return True
    cfg = get_settings()
    env = cfg.plantao_packs_environment
    if not _store_environment_matches():
        raise _unavailable()
    if event.get("environment") != env or event.get("is_family_share"):
        return True
    app_id = event.get("app_id")
    store = event.get("store")
    tx = event.get("transaction_id")
    timestamp = event.get("event_timestamp_ms")
    quantity = event.get("quantity", 1)
    if not isinstance(app_id, str) or not isinstance(store, str) or _apps().get(store) != app_id:
        logger.warning("Plantão receipt from unconfigured app or store")
        raise _unavailable()
    # RevenueCat only documents refund reversals on the App Store.
    if kind == "REFUND_REVERSED" and store != "APP_STORE":
        return True
    # Refunds and reversals follow the original transaction even after aliases or deletion.
    owner = _purchase_owner(event) if kind == "NON_RENEWING_PURCHASE" else None
    if (not isinstance(tx, str) or not tx.strip() or len(tx) > 512 or tx != tx.strip()
            or type(timestamp) is not int or not 0 < timestamp < 2**63
            or type(quantity) is not int or quantity != 1):
        raise _unavailable()
    result = await _call("plantao_receipt_event", {
        "p_user_id": owner, "p_product_id": sku, "p_type": kind, "p_store": store,
        "p_transaction_hash": hashlib.sha256(f"{env}:{tx}".encode()).hexdigest(), "p_event_ms": timestamp,
    })
    if result.get("status") not in {"recorded", "updated", "duplicate", "no_account", "conflict"}:
        raise _unavailable()
    if result["status"] in ("conflict", "no_account"):
        logger.warning("Plantão purchase not delivered: %s", result["status"])
    return True


async def wallet(user: AuthUser) -> dict:
    if not plantao_wallet.enabled():
        return {"enabled": False}
    try:
        state = await plantao_wallet.balance(user)
        rows = await db.select_many(
            "plantao_receipts", {"user_id": user.id, "refunded": "false"},
            select="id,product_id", order="applied_at.desc,id.desc", limit=1,
            op_filters={"applied_at": "not.is.null"},
        )
    except (plantao.PlantaoUnavailable, HTTPException, httpx.HTTPError, ValueError) as exc:
        raise _unavailable() from exc
    cfg = get_settings()
    can_sell = (cfg.plantao_packs_enabled and _apps() and cfg.revenuecat_webhook_auth.strip()
                and _store_environment_matches() and not state["unlimited"])
    products = [
        {"productId": sku, "seconds": seconds}
        for sku, seconds in PACKS.items() if seconds != 7200 or cfg.plantao_packs_120_enabled
    ] if can_sell else []
    return {
        "enabled": True, **state, "products": products, "bonusPercent": 5,
        "lastPurchaseId": rows[0]["id"] if rows else None,
        "lastPurchaseProductId": rows[0]["product_id"] if rows else None,
    }


_BANKS = {"en": lambda: catalog()["A1"], "es": spanish_cards, "pt": portuguese_cards}


def _deck_language(prompt: str) -> str:
    if prompt in SPANISH_PROMPTS:
        return "es"
    return "pt" if prompt in PORTUGUESE_PROMPTS else "en"


def _deck(target: str = "en") -> list[dict]:
    # The server grades a fresh, private deck. Existing trail results contain client-reported scores.
    questions = []
    bank = _BANKS[target]()
    for item in _rng.sample(bank, 5):
        indices = _rng.sample(range(3), 3)
        questions.append({
            **item,
            "options": [item["options"][i] for i in indices],
            "correct": indices.index(item["correct"]),
        })
    return questions


async def challenge(user: AuthUser, answer: ChallengeAnswer | None = None, *, target: str = "en") -> dict:
    if not plantao_wallet.enabled():
        raise _unavailable()
    params = {"p_user_id": user.id}
    if answer is None:
        params["p_candidate"] = _deck(target)
    else:
        params.update(p_id=str(answer.id), p_answers=answer.answers)
    result = await _call("plantao_wallet_challenge", params)
    if result.get("stale"):
        raise HTTPException(409, "Challenge no longer open")
    if answer is None and result.get("questions"):
        # Never relabel a review just because the account has switched courses.
        result["targetLanguage"] = _deck_language(result["questions"][0]["prompt"])
    return result
