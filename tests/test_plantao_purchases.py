"""Consumables use authenticated, production notifications. The app never supplies a balance."""
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.core.config import get_settings
from app.services import plantao_purchases as purchases
from app.services import revenuecat

USER = "00000000-0000-0000-0000-000000000001"
KEY = {"Authorization": "Bearer rc-test"}
PATH = "/api/revenuecat/wallet"
HOOK = "/api/revenuecat/webhook"
EVENT = {"type": "NON_RENEWING_PURCHASE", "id": "delivery-1", "transaction_id": "real-store-id",
         "app_user_id": USER, "app_id": "ios", "product_id": "flueai_plantao_20", "store": "APP_STORE",
         "environment": "PRODUCTION", "event_timestamp_ms": 1770000000000}
BALANCE = {"welcomeSeconds": 300, "monthlySeconds": 0, "monthlyLimit": 3600, "freeSeconds": 0,
           "paidSeconds": 1200, "bonusSeconds": 24, "availableSeconds": 1224, "unlimited": False,
           "activeSession": False}


@pytest.fixture
def wallet(monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "plantao_wallet_enabled", True)
    monkeypatch.setattr(cfg, "plantao_wallet_launch_at", "2020-01-01T00:00:00+00:00")
    monkeypatch.setattr(cfg, "plantao_packs_enabled", True)
    monkeypatch.setattr(cfg, "plantao_packs_app_ids", "ios, android")
    monkeypatch.setattr(cfg, "revenuecat_webhook_auth", KEY["Authorization"])
    rpc = AsyncMock(return_value={"status": "recorded"})
    monkeypatch.setattr(purchases.db, "rpc", rpc)
    monkeypatch.setattr(purchases.db, "select_many", AsyncMock(return_value=[]))
    return rpc


def test_off_and_authenticated_only(client, auth_headers):
    assert client.get(PATH).status_code == 401
    assert client.get(PATH, headers=auth_headers).json() == {"enabled": False}
    assert client.post(PATH + "/challenge", headers=auth_headers).status_code == 503


def test_subscription_expended_allows_topups_and_pause_does_not_hide_purchases(wallet, client, auth_headers):
    wallet.return_value = BALANCE
    purchases.db.select_many.return_value = [{"id": "opaque", "product_id": EVENT["product_id"]}]
    response = client.get(PATH, headers=auth_headers)
    assert "no-store" in response.headers["cache-control"]
    assert response.json()["availableSeconds"] == 1224
    assert response.json()["lastPurchaseId"] == "opaque"
    assert purchases.db.select_many.call_args.args[1] == {"user_id": USER, "refunded": "false"}
    assert [item["seconds"] for item in response.json()["products"]] == [1200, 3600]
    get_settings().plantao_packs_120_enabled = True
    assert client.get(PATH, headers=auth_headers).json()["products"][-1]["seconds"] == 7200
    get_settings().plantao_packs_enabled = False
    state = client.get(PATH, headers=auth_headers).json()
    assert state["products"] == [] and state["paidSeconds"] == 1200


def test_empty_or_corrupt_rpc_never_grants_or_leaks(wallet, client, auth_headers):
    wallet.return_value = {**BALANCE, "availableSeconds": 5000}
    response = client.get(PATH, headers=auth_headers)
    assert response.status_code == 503 and "no-store" in response.headers["cache-control"]
    wallet.side_effect = HTTPException(502, "sensitive store payload")
    bad = client.post(HOOK, headers=KEY, json={"event": EVENT})
    assert bad.status_code == 503 and "sensitive" not in bad.text


@pytest.mark.parametrize("store,app", [("APP_STORE", "ios"), ("PLAY_STORE", "android")])
def test_deliveries_and_refunds_share_a_store_key_even_while_sales_off(wallet, client, store, app):
    get_settings().plantao_packs_enabled = False
    assert client.post(HOOK, json={"event": EVENT}).status_code == 401
    wallet.assert_not_called()
    for kind in ["NON_RENEWING_PURCHASE", "CANCELLATION", "REFUND_REVERSED"]:
        data = {**EVENT, "app_id": app, "store": store, "type": kind, "id": kind}
        assert client.post(HOOK, headers=KEY, json={"event": data}).status_code == 200
    params = [call.args[1] for call in wallet.call_args_list]
    assert len(params) == 3 and {arg["p_user_id"] for arg in params} == {USER}
    assert len({arg["p_transaction_hash"] for arg in params}) == 1
    assert EVENT["transaction_id"] not in str(params)
    assert all(call.args[0] == "plantao_receipt_event" for call in wallet.call_args_list)


@pytest.mark.parametrize("change", [
    {"environment": "SANDBOX"}, {"is_family_share": True}, {"app_user_id": "$RCAnonymousID:0"},
    {"product_id": "flueai_plantao_600"}, {"type": "TEST"}, {"quantity": 2}, {"store": "STRIPE"},
    {"transaction_id": ""}, {"app_id": "other"}, {"event_timestamp_ms": None},
])
def test_bad_webhooks_grant_nothing(wallet, client, change):
    assert client.post(HOOK, headers=KEY, json={"event": {**EVENT, **change}}).status_code in (200, 503)
    wallet.assert_not_called()


def test_sandbox_only_in_isolated_environment(wallet, client):
    get_settings().plantao_packs_environment = "SANDBOX"
    data = {"event": {**EVENT, "environment": "SANDBOX"}}
    get_settings().app_env = "production"
    assert client.post(HOOK, headers=KEY, json=data).status_code == 503
    wallet.assert_not_called()
    get_settings().app_env = "staging"
    assert client.post(HOOK, headers=KEY, json=data).status_code == 200
    wallet.assert_called_once()


def test_consumable_cannot_become_a_subscription():
    state = revenuecat.state_from_subscriber({"entitlements": {
        "pro": {"product_identifier": EVENT["product_id"], "expires_date": None}}})
    assert state["entitlement"] is None and state["product_id"] is None
    assert not revenuecat.subscription_info(state).isSubscribed
    assert not revenuecat.subscription_info({
        "entitlement": "pro", "product_id": EVENT["product_id"], "expires_at": None,
    }).isSubscribed


def test_quiz_binds_account_and_server_deck_and_rejects_scores(wallet, client, auth_headers):
    wallet.return_value = {"complete": True}
    res = client.post(PATH + "/challenge", headers=auth_headers)
    assert res.json() == {"complete": True} and "no-store" in res.headers["cache-control"]
    params = wallet.call_args.args[1]
    assert params["p_user_id"] == USER
    assert len(params["p_candidate"]) == 5
    assert all(question["correct"] in (0, 1, 2) for question in params["p_candidate"])
    answer = {"id": USER, "answers": [0, 1, 2, 0, 1]}
    for invalid in [{"score": 5}, {"answers": [True] * 5}, {"answers": [0] * 4}, {"user_id": USER}]:
        assert client.post(PATH + "/answer", headers=auth_headers, json={**answer, **invalid}).status_code == 422
    wallet.assert_called_once()
    wallet.return_value = {"stale": True}
    assert client.post(PATH + "/answer", headers=auth_headers, json=answer).status_code == 409
    assert wallet.call_args.args[1] == {"p_user_id": USER, "p_id": USER, "p_answers": answer["answers"]}
