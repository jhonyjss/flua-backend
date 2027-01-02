"""RevenueCat webhook and the app's post-purchase sync (app/services/revenuecat.py)."""
import hmac

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response

from app.core.auth import AuthUser
from app.core.config import get_settings
from app.core.rate_limit import rate_limited
from app.schemas.plantao import PlantaoTarget
from app.schemas.users import SubscriptionInfo
from app.services import paid_subscriptions, plan_language, plantao_purchases, revenuecat

router = APIRouter(prefix="/api/revenuecat", tags=["billing"])


@router.post("/webhook")
async def webhook(request: Request, authorization: str = Header(default="")) -> dict:
    expected = get_settings().revenuecat_webhook_auth
    if not expected:
        raise HTTPException(503, "RevenueCat webhook is not configured")
    if not hmac.compare_digest(authorization.encode(), expected.encode()):
        raise HTTPException(401, "Invalid webhook authorization")
    body = await request.json()
    event = body.get("event") if isinstance(body, dict) else None
    if not isinstance(event, dict):
        raise HTTPException(400, "Invalid webhook event")
    if await plantao_purchases.process_purchase(event):
        return {"ok": True}
    # A failure reading RevenueCat raises 502, and RevenueCat retries the delivery later.
    failure = None
    for user_id in revenuecat.event_user_ids(event):
        former = event.get("type") == "TRANSFER" and user_id not in (event.get("transferred_to") or [])
        try:
            await revenuecat.sync(user_id, event_id=event.get("id"), former_owner=former)
        except HTTPException as error:
            # A former owner with ambiguous subscriptions must not block the recipient.
            failure = error
    if failure is not None:
        raise failure
    # After the plan: measuring a sale never delays or blocks what the buyer paid for.
    await paid_subscriptions.record(event)
    return {"ok": True}


@router.post("/sync", response_model=SubscriptionInfo)
async def sync_after_purchase(
    response: Response,
    user: AuthUser = Depends(rate_limited("revenuecat_sync", max_requests=10, window_seconds=60)),
) -> SubscriptionInfo:
    """Called by the app right after a purchase or a restore, so the plan unlocks without waiting for
    the webhook (which can take up to a minute)."""
    response.headers["Cache-Control"] = "private, no-store"
    return await revenuecat.sync(user.id)


def _private(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


_wallet_user = rate_limited("plantao_wallet", max_requests=45, window_seconds=60)
_challenge_user = rate_limited("plantao_wallet_challenge", max_requests=20, window_seconds=60)


@router.get("/wallet", dependencies=[Depends(_private)])
async def wallet(user: AuthUser = Depends(_wallet_user)) -> dict:
    return await plantao_purchases.wallet(user)


@router.post("/wallet/challenge", dependencies=[Depends(_private)])
async def challenge(targetLanguage: PlantaoTarget = "en", user: AuthUser = Depends(_challenge_user)) -> dict:
    # Only what begins is refused. An answer never is.
    await plan_language.require(user.id, targetLanguage)
    return await plantao_purchases.challenge(user, target=targetLanguage)


@router.post("/wallet/answer", dependencies=[Depends(_private)])
async def answer(body: plantao_purchases.ChallengeAnswer, user: AuthUser = Depends(_challenge_user)) -> dict:
    return await plantao_purchases.challenge(user, body)
