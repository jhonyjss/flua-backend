"""Plantão com a Flua (app only; spec flueai-app docs/specs/2026-12-08-plantao-com-a-flua.md):
what the central tab button opens, and what the form shows."""
import httpx

USER_ID = "00000000-0000-0000-0000-000000000001"  # conftest.make_token's default subject
# Another account's free minutes, in the same table: a read that does not filter by account sees them.
OTHER_ACCOUNT_FREE = {"user_id": "00000000-0000-0000-0000-000000000002", "consumed_seconds": 120}


def _backend(*, plan_level=None, role="student", free_consumed=None, free_read_fails=False,
             month_consumed=0, stripe_fails=False):
    """Supabase as seen from the backend. `free_consumed` is the account's spent free Plantão seconds
    (None = no row yet); `month_consumed` the month's pool of Flua minutes."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if "stripe_subscriptions" in path:
            if stripe_fails:
                return httpx.Response(500, json={"message": "down"})
            rows = [] if plan_level is None else [{"status": "active", "plan_level": plan_level}]
            return httpx.Response(200, json=rows)
        if "profiles" in path:
            return httpx.Response(200, json=[{"id": "u", "role": role}])
        if "plantao_free_minutes" in path:
            if free_read_fails:
                return httpx.Response(500, json={"message": "down"})
            rows = [] if free_consumed is None else [{"user_id": USER_ID, "consumed_seconds": free_consumed}]
            if request.url.params.get("user_id") != f"eq.{USER_ID}":
                rows = [OTHER_ACCOUNT_FREE, *rows]
            return httpx.Response(200, json=rows)
        if "conversation_credits" in path:
            rows = [{"id": "month-1", "consumed_seconds": month_consumed}] if month_consumed else []
            return httpx.Response(200, json=rows)
        return httpx.Response(200, json=[])

    return handler


def _context(client, auth_headers):
    return client.get("/api/plantao/context", headers=auth_headers)


EMPTY_HISTORY = {"lastLevel": None, "lastTopic": None, "lastTopics": []}


def test_subscriber_opens_the_form_with_the_month_left(client, auth_headers, mock_transport):
    mock_transport(_backend(plan_level="starter_monthly", month_consumed=600))
    res = _context(client, auth_headers)
    assert res.status_code == 200
    assert res.json() == {
        "destination": "form", "freeSecondsRemaining": None, "monthSecondsRemaining": 3000, **EMPTY_HISTORY,
    }


def test_subscriber_with_the_month_spent_still_opens_the_form(client, auth_headers, mock_transport):
    # The session refuses with "Seus minutos deste mês acabaram", as in the lesson; the button never
    # sends a subscriber to Planos.
    mock_transport(_backend(plan_level="pro_yearly", month_consumed=120 * 60))
    assert _context(client, auth_headers).json() == {
        "destination": "form", "freeSecondsRemaining": None, "monthSecondsRemaining": 0, **EMPTY_HISTORY,
    }


def test_admin_opens_the_form_without_limits(client, auth_headers, mock_transport):
    mock_transport(_backend(role="admin"))
    assert _context(client, auth_headers).json() == {
        "destination": "form", "freeSecondsRemaining": None, "monthSecondsRemaining": None, **EMPTY_HISTORY,
    }


def test_new_account_has_the_two_free_minutes(client, auth_headers, mock_transport):
    mock_transport(_backend())
    assert _context(client, auth_headers).json() == {
        "destination": "form", "freeSecondsRemaining": 120, "monthSecondsRemaining": None, **EMPTY_HISTORY,
    }


def test_account_with_free_seconds_left_opens_the_form(client, auth_headers, mock_transport):
    mock_transport(_backend(free_consumed=75))
    assert _context(client, auth_headers).json() == {
        "destination": "form", "freeSecondsRemaining": 45, "monthSecondsRemaining": None, **EMPTY_HISTORY,
    }


def test_account_that_spent_the_free_minutes_goes_to_plans(client, auth_headers, mock_transport):
    mock_transport(_backend(free_consumed=120))
    assert _context(client, auth_headers).json() == {
        "destination": "plans", "freeSecondsRemaining": 0, "monthSecondsRemaining": None, **EMPTY_HISTORY,
    }


def test_unreadable_subscription_fails_open_like_the_other_budgets(client, auth_headers, mock_transport):
    mock_transport(_backend(stripe_fails=True, free_consumed=120))
    assert _context(client, auth_headers).json()["destination"] == "form"


def test_unreadable_free_minutes_is_an_error_not_a_guess(client, auth_headers, mock_transport):
    # Neither "form" (free time the account may not have) nor "plans" (a paywall it may not deserve).
    mock_transport(_backend(free_read_fails=True))
    res = _context(client, auth_headers)
    assert res.status_code == 503
    assert res.json()["detail"]["code"] == "plantao_unavailable"


def test_context_needs_a_session(client):
    assert client.get("/api/plantao/context").status_code == 401
