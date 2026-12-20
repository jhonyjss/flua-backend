"""Exercise the local-only Test Store adapter without making network requests."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException

from scripts import wallet_test_store as bridge

KEY = "test_" + "a" * 22
OWNER = "00000000-0000-0000-0000-000000000001"
ITEM = {"store": "test_store", "is_sandbox": True, "id": "order1", "purchase_date": "2026-12-20T01:00:00Z"}


def account(*items):
    return {"original_app_user_id": OWNER, "non_subscriptions": {bridge.SKUS[0]: list(items)}}


@pytest.mark.parametrize("key", ["", "test_", "appl_" + "a" * 24, "goog_" + "b" * 24, KEY + " "])
def test_key_must_be_test_store(key):
    with pytest.raises(ValueError):
        bridge.check_key(key)


def test_filter_other_stores_and_unsupported_packs():
    data = account(dict(ITEM, store="app_store"), dict(ITEM, is_sandbox=False), dict(ITEM, is_sandbox=1))
    data["non_subscriptions"]["flueai_plantao_120"] = [ITEM]
    assert list(bridge.verified_events(data, OWNER)) == []
    with pytest.raises(ValueError):
        list(bridge.verified_events(account(ITEM), "another"))


@pytest.mark.parametrize("changes", [{"id": ""}, {"quantity": 2}, {"quantity": True},
                                     {"purchase_date": "2026-12-20"}, {"refunded_at": "invalid"}])
def test_bad_transaction_rejected(changes):
    with pytest.raises(ValueError):
        list(bridge.verified_events(account(dict(ITEM, **changes)), OWNER))


def test_explicit_refund_keeps_transaction_identity():
    order, refund = bridge.verified_events(account(ITEM, dict(ITEM, refunded_at="2026-12-20T02:00:00Z")), OWNER)
    assert order["transaction_id"] == refund["transaction_id"] == "TEST_STORE:order1"
    assert order["type"] == "NON_RENEWING_PURCHASE"
    assert refund["type"] == "CANCELLATION"
    assert order["event_timestamp_ms"] < refund["event_timestamp_ms"]


@pytest.fixture
def local(monkeypatch):
    cfg = SimpleNamespace(app_env="staging", plantao_packs_environment="SANDBOX", supabase_url="",
                          supabase_service_key="", plantao_packs_app_ids="APP_STORE:ios-test,PLAY_STORE:android-test")
    monkeypatch.setattr(bridge.plantao_purchases, "get_settings", lambda: cfg)
    process = AsyncMock()
    monkeypatch.setattr(bridge.plantao_purchases, "process_purchase", process)
    return cfg, process


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["supabase_url", "supabase_service_key", "plantao_packs_app_ids",
                                   "app_env", "plantao_packs_environment"])
async def test_refuses_other_settings(local, field):
    cfg, process = local
    setattr(cfg, field, "production")
    with pytest.raises(RuntimeError):
        await bridge.refresh_test_store(cfg, OWNER, KEY)
    process.assert_not_awaited()


@pytest.mark.asyncio
async def test_atomic_validation_and_ordered_replay(local, monkeypatch):
    cfg, process = local
    data = account(dict(ITEM, id="order2"))
    data["non_subscriptions"][bridge.SKUS[1]] = [dict(ITEM, purchase_date="2026-12-19T23:00:00Z")]
    client = httpx.AsyncClient

    def respond(request):
        assert request.url == f"https://api.revenuecat.com/v1/subscribers/{OWNER}"
        assert request.headers["X-Is-Sandbox"] == "true"
        assert request.headers["Authorization"] == f"Bearer {KEY}"
        return httpx.Response(200, json={"subscriber": data})

    monkeypatch.setattr(bridge.httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(respond), **kw))
    for _ in range(2):
        await bridge.refresh_test_store(cfg, OWNER, KEY)
    calls = [call.args[0] for call in process.await_args_list]
    assert calls[:2] == calls[2:]
    assert [event["product_id"] for event in calls[:2]] == list(reversed(bridge.SKUS))
    assert all(event["environment"] == "SANDBOX" and event["app_id"] == "ios-test" for event in calls)
    data["non_subscriptions"][bridge.SKUS[1]][0]["id"] = ""
    with pytest.raises(HTTPException) as error:
        await bridge.refresh_test_store(cfg, OWNER, KEY)
    assert error.value.status_code == 503
    assert process.await_count == 4
