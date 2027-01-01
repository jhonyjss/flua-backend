"""Store subscription purchases that were charged: one `subscription_purchase` row per store transaction, written
only from RevenueCat's authenticated webhook. `first_known` needs every piece of evidence. What the evidence does
not settle is `indeterminate`, with the reason. Trials, sandbox purchases, renewals and minute packs are no row."""
import json

import httpx
import pytest

USER = "00000000-0000-0000-0000-000000000001"  # make_token's default subject
OTHER = "00000000-0000-0000-0000-000000000002"
SECRET = "Bearer rc-webhook-secret"
BOUGHT_AT_MS = 1_798_761_600_000  # 2027-01-01T00:00:00Z
BOUGHT_AT = "2027-01-01T00:00:00Z"


@pytest.fixture(autouse=True)
def revenuecat_env(monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("REVENUECAT_SECRET_KEY", "sk_rc_test")
    monkeypatch.setenv("REVENUECAT_WEBHOOK_AUTH", SECRET)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def subscription(**patch) -> dict:
    return {
        "is_sandbox": False, "store": "play_store", "period_type": "normal",
        "original_purchase_date": BOUGHT_AT, "purchase_date": BOUGHT_AT, "expires_date": "2099-01-01T00:00:00Z",
        "unsubscribe_detected_at": None, "billing_issues_detected_at": None, **patch,
    }


class Providers:
    """RevenueCat and PostgREST. `app_events` keeps the table's rule: event_id is unique, the first row stays."""

    def __init__(self, subscriptions: dict | None = None, *, events_status: int = 201):
        self.subscriptions = {"flueai_pro_monthly": subscription()} if subscriptions is None else subscriptions
        self.events_status = events_status
        self.events: dict[str, dict] = {}
        self.event_writes = 0
        self.plan_writes = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.revenuecat.com":
            entitlements = {"pro": {"expires_date": "2099-01-01T00:00:00Z", "product_identifier": next(iter(self.subscriptions))}}
            return httpx.Response(200, json={"subscriber": {"entitlements": entitlements, "subscriptions": self.subscriptions}})
        if request.url.path.endswith("/app_store_subscriptions"):
            self.plan_writes += 1
            return httpx.Response(200 if request.method == "PATCH" else 201, json=[])
        if request.url.path.endswith("/app_events") and request.method == "POST":
            self.event_writes += 1
            if self.events_status != 201:
                return httpx.Response(self.events_status, json={"message": "db down"})
            assert request.url.params["on_conflict"] == "event_id"
            assert "resolution=ignore-duplicates" in request.headers["prefer"]
            rows = json.loads(request.content)
            for row in rows if isinstance(rows, list) else [rows]:
                self.events.setdefault(row["event_id"], row)
            return httpx.Response(201, json=[])
        return httpx.Response(200, json=[])


def event(**patch) -> dict:
    return {
        "id": "evt_1", "type": "INITIAL_PURCHASE", "environment": "PRODUCTION", "app_user_id": USER,
        "product_id": "flueai_pro_monthly:monthly", "store": "PLAY_STORE", "period_type": "NORMAL",
        "original_transaction_id": "GPA.test-1", "original_app_user_id": USER, "aliases": [USER],
        "price": 5.5, "price_in_purchased_currency": 29.9, "currency": "BRL",
        "purchased_at_ms": BOUGHT_AT_MS, "transaction_id": "GPA.test-1", **patch,
    }


def deliver(client, body: dict) -> httpx.Response:
    return client.post("/api/revenuecat/webhook", json={"api_version": "1.0", "event": body},
                       headers={"Authorization": SECRET})


def statuses(world: Providers) -> list[tuple[str, str | None]]:
    return sorted((row["params"]["status"], row["params"]["reason"]) for row in world.events.values())


@pytest.mark.parametrize(("store", "platform"), [("PLAY_STORE", "android"), ("APP_STORE", "ios")])
def test_a_charge_with_nothing_earlier_on_record_is_first_known(client, mock_transport, store, platform):
    world = Providers()
    mock_transport(world)
    assert deliver(client, event(store=store)).status_code == 200
    [row] = world.events.values()
    assert {k: v for k, v in row.items() if k != "event_id"} == {
        "user_id": USER,
        "name": "subscription_purchase",
        "occurred_at": "2027-01-01T00:00:00+00:00",
        "client": platform,
        "app_version": "",
        "params": {
            "status": "first_known", "reason": None, "product": "flueai_pro_monthly:monthly",
            "value": 29.9, "currency": "BRL", "trial_conversion": False, "provider_event_id": "evt_1",
        },
    }


def test_an_account_that_was_anonymous_before_signing_in_is_still_one_buyer(client, mock_transport):
    """Purchases.logIn leaves the anonymous id among the aliases."""
    world = Providers()
    mock_transport(world)
    anonymous = "$RCAnonymousID:abc"
    deliver(client, event(original_app_user_id=anonymous, aliases=[anonymous, USER]))
    assert statuses(world) == [("first_known", None)]


@pytest.mark.parametrize("change", [
    {"purchased_at_ms": BOUGHT_AT_MS + 999},  # the customer record has whole seconds
    {"period_type": "INTRO"},
    {"period_type": "PREPAID"},
    {"app_user_id": "AAAAAAAA-0000-0000-0000-000000000001"},
], ids=str)
def test_a_fact_written_another_way_is_still_evidence(client, mock_transport, change):
    user = "aaaaaaaa-0000-0000-0000-000000000001"  # with letters: upper case is the same account
    body = event(app_user_id=user, original_app_user_id=user, aliases=[user]) | change
    world = Providers()
    mock_transport(world)
    assert deliver(client, body).status_code == 200
    assert statuses(world) == [("first_known", None)]
    assert [row["user_id"] for row in world.events.values()] == [user]


# ── Deduplication, order and concurrency ──────────────────────────────────────


def test_the_same_delivery_twice_is_one_row(client, mock_transport):
    world = Providers()
    mock_transport(world)
    assert [deliver(client, event()).status_code for _ in range(2)] == [200, 200]
    assert world.event_writes == 2  # the repeat reached the table, and the table kept one
    assert len(world.events) == 1


def test_two_events_for_one_transaction_are_one_row(client, mock_transport):
    world = Providers()
    mock_transport(world)
    deliver(client, event())
    deliver(client, event(id="evt_2"))
    assert world.event_writes == 2
    assert len(world.events) == 1


def test_the_same_transaction_number_in_the_two_stores_is_two_purchases(client, mock_transport):
    world = Providers()
    mock_transport(world)
    deliver(client, event(store="PLAY_STORE"))
    deliver(client, event(id="evt_2", store="APP_STORE"))
    assert len(world.events) == 2


@pytest.mark.parametrize("order", [("first", "change"), ("change", "first")], ids=["in order", "out of order"])
def test_a_plan_change_is_never_a_second_first_in_any_order(client, mock_transport, order):
    """Google Play sends INITIAL_PURCHASE again, with a new transaction, on an immediate plan change."""
    world = Providers({
        "flueai_pro_monthly": subscription(),
        "flueai_pro_yearly": subscription(original_purchase_date="2027-01-05T00:00:00Z"),
    })
    mock_transport(world)
    events = {
        "first": event(),
        "change": event(id="evt_2", product_id="flueai_pro_yearly:yearly", transaction_id="GPA.test-2",
                        original_transaction_id="GPA.test-2", purchased_at_ms=BOUGHT_AT_MS + 4 * 86_400_000),
    }
    for name in order:
        assert deliver(client, events[name]).status_code == 200
    assert {row["params"]["provider_event_id"]: row["params"]["status"] for row in world.events.values()} == {
        "evt_1": "first_known", "evt_2": "indeterminate"}


def test_two_deliveries_at_the_same_time_are_one_row(mock_transport):
    """Both are past the customer lookup before either one writes."""
    import asyncio

    from app.services import paid_subscriptions

    world, waiting = Providers(), []

    async def run() -> None:
        both_looked_up = asyncio.Event()

        async def transport(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/app_events"):
                waiting.append(request)
                if len(waiting) == 2:
                    both_looked_up.set()
                await asyncio.wait_for(both_looked_up.wait(), 5)
            return world(request)

        mock_transport(transport)
        await asyncio.gather(paid_subscriptions.record(event()), paid_subscriptions.record(event()))

    asyncio.run(run())
    assert world.event_writes == 2
    assert len(world.events) == 1


# ── What the evidence does not settle ─────────────────────────────────────────


@pytest.mark.parametrize("earlier", [
    # RevenueCat's date says "first recorded purchase", charged or not. Each of these may hide a payment.
    {"flueai_pro_monthly": {"original_purchase_date": "2026-11-20T00:00:00Z"}},  # came back, or an unpaid trial
    {"flueai_pro_monthly": {"original_purchase_date": "2026-12-31T23:59:59Z"}},  # one second earlier is earlier
    {"flueai_starter_monthly": {"original_purchase_date": "2026-11-20T00:00:00Z"}},
    {"flueai_starter_monthly": {"original_purchase_date": "2026-12-31T23:59:59Z"}},
    {"flueai_starter_monthly": {"original_purchase_date": "2026-11-20T00:00:00Z", "period_type": "trial"}},
    {"flueai_starter_monthly": {"original_purchase_date": None}},
    {"flueai_starter_monthly": {"original_purchase_date": "yesterday"}},
    {"flueai_starter_monthly": {"original_purchase_date": "2027-01-05T00:00:00"}},  # no time zone
    {"flueai_starter_monthly": {"is_sandbox": None, "original_purchase_date": "2027-01-05T00:00:00Z"}},
], ids=str)
def test_a_possible_earlier_subscription_is_indeterminate(client, mock_transport, earlier):
    world = Providers({"flueai_pro_monthly": subscription(),
                       **{product: subscription(**patch) for product, patch in earlier.items()}})
    mock_transport(world)
    # The neighbour is test_a_later_or_sandbox_subscription…: the same shape with nothing earlier is first_known.
    import asyncio

    from app.services import paid_subscriptions

    asyncio.run(paid_subscriptions.record(event()))
    assert statuses(world) == [("indeterminate", "history")]


@pytest.mark.parametrize("other", [
    {"original_purchase_date": "2027-01-01T00:00:01Z"},
    {"original_purchase_date": "2026-11-20T00:00:00Z", "is_sandbox": True},
], ids=str)
def test_a_later_or_sandbox_subscription_is_not_an_earlier_one(client, mock_transport, other):
    world = Providers({"flueai_pro_monthly": subscription(), "flueai_starter_monthly": subscription(**other)})
    mock_transport(world)
    assert deliver(client, event()).status_code == 200
    assert statuses(world) == [("first_known", None)]


def test_a_customer_record_without_the_purchase_proves_nothing(mock_transport):
    import asyncio

    from app.services import paid_subscriptions

    world = Providers({"flueai_starter_monthly": subscription(original_purchase_date="2027-01-05T00:00:00Z")})
    mock_transport(world)
    asyncio.run(paid_subscriptions.record(event()))
    assert statuses(world) == [("indeterminate", "not_on_record")]


def test_a_trial_is_no_row_and_its_conversion_is_a_charge_of_unproven_history(client, mock_transport):
    world = Providers({"flueai_pro_monthly": subscription(
        period_type="trial", original_purchase_date="2026-12-25T00:00:00Z", purchase_date="2026-12-25T00:00:00Z")})
    mock_transport(world)
    assert deliver(client, event(period_type="TRIAL", price=0, price_in_purchased_currency=0)).status_code == 200
    assert world.events == {}

    world.subscriptions = {"flueai_pro_monthly": subscription(original_purchase_date="2026-12-25T00:00:00Z")}
    converted = event(id="evt_2", type="RENEWAL", is_trial_conversion=True, transaction_id="GPA.test-1..0")
    assert deliver(client, converted).status_code == 200
    [row] = world.events.values()
    assert row["params"] == {
        "status": "indeterminate", "reason": "trial", "product": "flueai_pro_monthly:monthly",
        "value": 29.9, "currency": "BRL", "trial_conversion": True, "provider_event_id": "evt_2",
    }


@pytest.mark.parametrize(("change", "reason"), [
    ({"price_in_purchased_currency": None}, "price"),
    ({"price_in_purchased_currency": "29.9"}, "price"),
    ({"price_in_purchased_currency": True}, "price"),
    ({"price_in_purchased_currency": -29.9}, "price"),
    ({"currency": None}, "price"),
    ({"period_type": None}, "period"),
    ({"purchased_at_ms": None}, "date"),
    ({"product_id": None}, "product"),
    ({"transaction_id": None}, "transaction"),
    ({"original_transaction_id": None}, "history"),
    ({"original_transaction_id": "GPA.older"}, "history"),
    ({"aliases": [USER, OTHER]}, "identity"),
    ({"original_app_user_id": OTHER}, "identity"),
    ({"aliases": "broken"}, "identity"),
    ({"aliases": None}, "identity"),
    # The date comes first: the report must know that this purchase may be the oldest one.
    ({"purchased_at_ms": None, "price_in_purchased_currency": None}, "date"),
    ({"purchased_at_ms": None, "currency": None, "period_type": None}, "date"),
], ids=str)
def test_a_missing_or_ambiguous_fact_is_indeterminate(client, mock_transport, change, reason):
    world = Providers()
    mock_transport(world)
    assert deliver(client, event(**change)).status_code == 200
    assert statuses(world) == [("indeterminate", reason)]
    [row] = world.events.values()
    assert row["user_id"] == USER
    assert ("value" in row["params"]) is not (change.keys() & {"price_in_purchased_currency", "currency"})


def test_a_price_that_is_not_a_number_is_not_kept(mock_transport):
    import asyncio

    from app.services import paid_subscriptions

    world = Providers()
    mock_transport(world)
    asyncio.run(paid_subscriptions.record(event(price_in_purchased_currency=float("inf"))))
    assert statuses(world) == [("indeterminate", "price")]


def test_a_purchase_without_its_own_date_keeps_the_date_of_the_notice(client, mock_transport):
    world = Providers()
    mock_transport(world)
    deliver(client, event(purchased_at_ms=None, event_timestamp_ms=BOUGHT_AT_MS + 60_000))
    [row] = world.events.values()
    assert row["occurred_at"] == "2027-01-01T00:01:00+00:00"


# ── Aliases and transfers ─────────────────────────────────────────────────────


def test_an_anonymous_last_id_with_one_known_account_belongs_to_that_account(client, mock_transport):
    world = Providers()
    mock_transport(world)
    deliver(client, event(app_user_id="$RCAnonymousID:abc", original_app_user_id="$RCAnonymousID:abc",
                          aliases=["$RCAnonymousID:abc", USER]))
    [row] = world.events.values()
    assert row["user_id"] == USER


@pytest.mark.parametrize("aliases", [["$RCAnonymousID:abc"], ["$RCAnonymousID:abc", USER, OTHER]], ids=["none", "two"])
def test_a_purchase_of_no_single_account_is_logged_and_not_recorded(client, mock_transport, caplog, aliases):
    world = Providers()
    mock_transport(world)
    anonymous = "$RCAnonymousID:abc"
    assert deliver(client, event(app_user_id=anonymous, original_app_user_id=anonymous, aliases=aliases)).status_code == 200
    assert world.event_writes == 0
    assert "store purchase not recorded: no account, event evt_1" in caplog.text
    assert USER not in caplog.text


def test_a_transfer_is_not_a_purchase(client, mock_transport):
    world = Providers()
    mock_transport(world)
    res = deliver(client, {"id": "evt_t", "type": "TRANSFER", "environment": "PRODUCTION", "store": "APP_STORE",
                           "transferred_from": [OTHER], "transferred_to": [USER]})
    assert res.status_code == 200
    assert world.event_writes == 0


def test_a_new_account_on_an_old_store_subscription_is_indeterminate(client, mock_transport):
    """After a transfer the customer is new to us, and the store's own chain is older."""
    world = Providers()
    mock_transport(world)
    deliver(client, event(store="APP_STORE", transaction_id="200", original_transaction_id="100"))
    assert statuses(world) == [("indeterminate", "history")]


# ── Not a purchase ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("change", [
    {"environment": "SANDBOX"},
    {"environment": None},
    {"type": "RENEWAL"},
    {"type": "RENEWAL", "is_trial_conversion": False},
    {"type": "PRODUCT_CHANGE"},
    {"type": "CANCELLATION", "price_in_purchased_currency": -29.9},
    {"period_type": "TRIAL"},
    {"period_type": "PROMOTIONAL"},
    {"price_in_purchased_currency": 0},
    {"store": "PROMOTIONAL"},
    {"store": "STRIPE"},
    {"is_family_share": True},
], ids=str)
def test_what_was_not_charged_in_a_store_is_no_row(client, mock_transport, change):
    world = Providers()
    mock_transport(world)
    assert deliver(client, event(**change)).status_code == 200
    assert world.event_writes == 0
    # The neighbour: the same event without the change is recorded.
    assert deliver(client, event()).status_code == 200
    assert statuses(world) == [("first_known", None)]


@pytest.mark.parametrize(("change", "missing"), [
    ({"environment": None}, "environment"),
    ({"store": None}, "store"),
    ({"type": "RENEWAL"}, "is_trial_conversion"),
], ids=str)
def test_an_event_that_may_be_a_purchase_leaves_a_trace(client, mock_transport, caplog, change, missing):
    """Not recorded: without the environment it may be a test. The id finds it in RevenueCat's dashboard."""
    world = Providers()
    mock_transport(world)
    assert deliver(client, event(**change)).status_code == 200
    assert world.event_writes == 0
    assert f"store purchase not recorded: no {missing}, event evt_1" in caplog.text
    assert USER not in caplog.text


@pytest.mark.parametrize("change", [{"environment": "SANDBOX"}, {"type": "RENEWAL", "is_trial_conversion": False},
                                    {"type": "EXPIRATION", "environment": None}], ids=str)
def test_what_is_known_not_to_be_a_purchase_is_silent(client, mock_transport, caplog, change):
    mock_transport(Providers())
    deliver(client, event(**change))
    assert "not recorded" not in caplog.text


def test_a_staging_server_records_nothing(mock_transport, monkeypatch):
    import asyncio

    from app.core.config import get_settings
    from app.services import paid_subscriptions

    monkeypatch.setenv("APP_ENV", "staging")
    get_settings.cache_clear()
    world = Providers()
    mock_transport(world)
    asyncio.run(paid_subscriptions.record(event()))
    assert world.event_writes == 0


def test_a_review_account_sandbox_purchase_unlocks_the_plan_but_is_not_a_payment(client, mock_transport, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setenv("PERK_EXEMPT_USER_IDS", USER)
    get_settings.cache_clear()
    world = Providers({"flueai_pro_monthly": subscription(is_sandbox=True)})
    mock_transport(world)
    assert deliver(client, event(environment="SANDBOX")).status_code == 200
    assert world.plan_writes == 1
    assert world.event_writes == 0


def test_a_minute_pack_is_not_a_subscription(client, mock_transport):
    world = Providers()
    mock_transport(world)
    deliver(client, event(type="NON_RENEWING_PURCHASE", product_id="flueai_plantao_60"))
    deliver(client, event(product_id="flueai_plantao_60"))
    assert world.event_writes == 0


@pytest.mark.parametrize("unreachable", [False, True], ids=["refused", "unreachable"])
def test_a_failed_customer_lookup_writes_nothing_and_asks_for_a_retry(mock_transport, caplog, unreachable):
    """Recording it as indeterminate would freeze the doubt: the first row of a transaction stays."""
    import asyncio

    from fastapi import HTTPException

    from app.services import paid_subscriptions

    asked = []

    def down(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.host)
        if unreachable:
            raise httpx.ConnectError("no route")
        return httpx.Response(503, json={})

    mock_transport(down)
    with pytest.raises(HTTPException) as failure:
        asyncio.run(paid_subscriptions.record(event()))
    assert failure.value.status_code == 502
    assert asked == ["api.revenuecat.com"]
    cause = "ConnectError" if unreachable else "RevenueCat error 503"
    assert f"store purchase not recorded: {cause}, event evt_1" in caplog.text


def test_a_failed_record_asks_for_a_retry_after_the_plan_is_unlocked(client, mock_transport, caplog):
    world = Providers(events_status=500)
    mock_transport(world)
    res = deliver(client, event())
    assert res.status_code == 502
    assert "db down" not in res.text + caplog.text  # the database's text can hold an account id
    assert "store purchase not recorded: Supabase upsert error 500, event evt_1" in caplog.text
    assert world.plan_writes == 1
    assert world.event_writes == 1
    world.events_status = 201
    assert deliver(client, event()).status_code == 200
    assert len(world.events) == 1


def test_the_app_cannot_claim_a_payment(client, auth_headers, mock_transport):
    world = Providers()
    mock_transport(world)
    ids = ["5b1f0d2e-1c3a-4d5e-8f60-718293a4b5c6", "6c2e1f3a-2d4b-4e6f-9a71-8293a4b5c6d7"]
    body = {"client": "android", "appVersion": "1.2.0", "events": [
        {"eventId": ids[0], "name": "subscription_purchase", "occurredAt": BOUGHT_AT, "params": {}},
        {"eventId": ids[1], "name": "lesson_complete", "occurredAt": BOUGHT_AT, "params": {}},
    ]}
    assert client.post("/api/events", json=body, headers=auth_headers).status_code == 201
    assert [row["name"] for row in world.events.values()] == ["lesson_complete"]
    body["events"] = body["events"][:1]
    assert client.post("/api/events", json=body, headers=auth_headers).status_code == 201
    assert world.event_writes == 1
