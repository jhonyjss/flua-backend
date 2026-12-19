"""Consumables use authenticated, production notifications. The app never supplies a balance."""
from unittest.mock import AsyncMock

import pytest
from cryptography.fernet import Fernet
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
    monkeypatch.setattr(get_settings(), "plantao_media_key", Fernet.generate_key().decode())
    cfg = get_settings()
    monkeypatch.setattr(cfg, "plantao_wallet_enabled", True)
    monkeypatch.setattr(cfg, "plantao_wallet_launch_at", "2020-01-01T00:00:00+00:00")
    monkeypatch.setattr(cfg, "plantao_packs_enabled", True)
    monkeypatch.setattr(cfg, "plantao_packs_app_ids", "APP_STORE:ios, PLAY_STORE:android")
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
    # A reversal is only defined for the App Store. Refunds use the transaction owner.
    expected_types = ["NON_RENEWING_PURCHASE", "CANCELLATION"]
    if store == "APP_STORE":
        expected_types.append("REFUND_REVERSED")
    assert [arg["p_type"] for arg in params] == expected_types
    assert params[0]["p_user_id"] == USER
    assert all(arg["p_user_id"] is None for arg in params[1:])
    assert len({arg["p_transaction_hash"] for arg in params}) == 1
    assert EVENT["transaction_id"] not in str(params)
    assert all(call.args[0] == "plantao_receipt_event" for call in wallet.call_args_list)


@pytest.mark.parametrize("store,app", [("APP_STORE", "android"), ("PLAY_STORE", "ios")])
@pytest.mark.parametrize("kind", ["NON_RENEWING_PURCHASE", "CANCELLATION", "REFUND_REVERSED"])
def test_webhook_rejects_crossed_app_and_store_before_ledger(wallet, client, store, app, kind):
    event = {**EVENT, "app_id": app, "store": store, "type": kind}
    response = client.post(HOOK, headers=KEY, json={"event": event})
    assert response.status_code == 503
    wallet.assert_not_called()


@pytest.mark.parametrize("mapping", [
    "ios,android", "APP_STORE:ios,PLAY_STORE:ios", "APP_STORE:ios,PLAY_STORE:",
    "APP_STORE:ios,UNKNOWN:android", "APP_STORE:ios,android", "APP_STORE:ios",
    "APP_STORE:ios,APP_STORE:other,PLAY_STORE:android",
])
def test_invalid_app_mapping_hides_new_sales_without_losing_existing_balance(
    wallet, client, auth_headers, mapping,
):
    get_settings().plantao_packs_app_ids = mapping
    wallet.return_value = BALANCE
    state = client.get(PATH, headers=auth_headers).json()
    assert state["products"] == []
    assert state["paidSeconds"] == BALANCE["paidSeconds"]
    wallet.reset_mock()
    wallet.return_value = {"status": "recorded"}
    assert client.post(HOOK, headers=KEY, json={"event": EVENT}).status_code == 503
    wallet.assert_not_called()


OTHER = "abcccccc-0000-0000-0000-000000000002"
ANON = "$RCAnonymousID:0"


@pytest.mark.parametrize("identity", [
    {"app_user_id": ANON, "original_app_user_id": OTHER, "aliases": [ANON]},
    {"app_user_id": ANON, "original_app_user_id": ANON, "aliases": [OTHER, OTHER.upper()]},
    {"app_user_id": OTHER.upper(), "original_app_user_id": OTHER, "aliases": [OTHER, ANON]},
])
def test_one_account_in_revenuecat_history_owns_purchase(wallet, client, identity):
    data = {**EVENT, **identity}
    assert client.post(HOOK, headers=KEY, json={"event": data}).status_code == 200
    wallet.assert_called_once()
    assert wallet.call_args.args[1]["p_user_id"] == OTHER


@pytest.mark.parametrize("change", [
    {"aliases": [ANON, OTHER]}, {"original_app_user_id": OTHER},
    {"app_user_id": ANON, "aliases": [OTHER, USER]}, {"aliases": OTHER},
    {"aliases": [None]}, {"aliases": [42]}, {"original_app_user_id": {}},
    {"app_user_id": USER + "\n"},
])
def test_unresolved_or_malformed_purchase_identity_does_not_credit(wallet, client, change, caplog):
    response = client.post(HOOK, headers=KEY, json={"event": {**EVENT, **change}})
    assert response.status_code == 503
    wallet.assert_not_called()
    for private in (USER, OTHER, ANON, EVENT["transaction_id"]):
        assert private not in response.text + caplog.text


@pytest.mark.parametrize("kind", ["CANCELLATION", "REFUND_REVERSED"])
def test_refund_ignores_conflicting_user_ids(wallet, client, kind):
    data = {**EVENT, "type": kind, "app_user_id": OTHER, "original_app_user_id": USER, "aliases": [ANON, OTHER]}
    assert client.post(HOOK, headers=KEY, json={"event": data}).status_code == 200
    wallet.assert_called_once()
    assert wallet.call_args.args[1]["p_user_id"] is None


@pytest.mark.parametrize("sku", ["flueai_plantao_20", "flueai_plantao_60", "flueai_plantao_120"])
def test_google_play_uses_exact_one_time_product_id(wallet, client, auth_headers, sku):
    get_settings().plantao_packs_120_enabled = True
    wallet.return_value = BALANCE
    products = client.get(PATH, headers=auth_headers).json()["products"]
    assert sku in {item["productId"] for item in products}
    wallet.reset_mock()
    wallet.return_value = {"status": "recorded"}
    data = {**EVENT, "store": "PLAY_STORE", "app_id": "android", "product_id": sku}
    subscription = {**data, "product_id": f"{sku}:base-plan"}
    assert client.post(HOOK, headers=KEY, json={"event": subscription}).status_code == 200
    wallet.assert_not_called()
    assert client.post(HOOK, headers=KEY, json={"event": data}).status_code == 200
    wallet.assert_called_once()
    assert wallet.call_args.args[1]["p_product_id"] == sku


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


@pytest.mark.parametrize(("app_env", "store_env", "accept"), [
    ("staging", "PRODUCTION", False),
    ("staging", "SANDBOX", True),
    ("production", "SANDBOX", False),
    ("production", "PRODUCTION", True),
    ("development", "PRODUCTION", False),
    ("unknown", "PRODUCTION", False),
])
def test_sales_and_receipts_require_matching_environments(
    wallet, client, auth_headers, app_env, store_env, accept,
):
    cfg = get_settings()
    cfg.app_env = app_env
    cfg.plantao_packs_environment = store_env
    wallet.return_value = BALANCE
    state = client.get(PATH, headers=auth_headers).json()
    assert bool(state["products"]) is accept
    assert state["paidSeconds"] == BALANCE["paidSeconds"]
    wallet.reset_mock()
    wallet.return_value = {"status": "recorded"}
    res = client.post(HOOK, headers=KEY, json={"event": {**EVENT, "environment": store_env}})
    assert res.status_code == (200 if accept else 503)
    assert wallet.call_count == int(accept)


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
