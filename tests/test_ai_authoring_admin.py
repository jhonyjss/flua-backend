"""The site's AI authoring routes are for admins only (flueai-app docs/specs/2026-12-11-seguranca-voz-e-contas.md,
ticket A2), except /api/ai/assist, which the rooms' guide uses for learners: it stays open to signed-in accounts
with 10 calls a minute and a size cap (owner's decision D2, 11/12/2026). Seam: the four /api/ai routes, with
Supabase, Anthropic and Replicate faked at the HTTP boundary."""
import json

import httpx
import pytest

from tests.conftest import make_token
from tests.test_plantao import USER_ID

# Spec change (D2): /api/ai/assist left this admin-only list.
ROUTES = {
    "generate-class": ("/api/ai/generate-class", {"topic": "Greetings"}, "api.anthropic.com"),
    "generate-room": ("/api/ai/generate-room", {"prompt": "A café in London"}, "api.anthropic.com"),
    "generate-image": ("/api/ai/generate-image", {"prompt": "A café", "quality": "fast"}, "api.replicate.com"),
}


@pytest.fixture(autouse=True)
def replicate_key(monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setenv("REPLICATE_API_KEY", "r8-test")
    get_settings.cache_clear()


def _backend(calls, *, role="student", profile_fails=False):
    """`calls` collects the host of every provider call and ("profiles", account) for each profile read."""

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if "profiles" in request.url.path:
            calls.append(("profiles", request.url.params.get("id")))
            if profile_fails:
                return httpx.Response(500, json={"message": "down"})
            return httpx.Response(200, json=[{"id": USER_ID, "role": role}])
        if host == "api.anthropic.com":
            calls.append(("provider", host))
            return httpx.Response(200, json={"content": [{"type": "text", "text": json.dumps({"title": "x"})}]})
        if host == "api.replicate.com":
            calls.append(("provider", host))
            return httpx.Response(500, json={"detail": "down"})  # the route answers without an image
        return httpx.Response(200, json=[])

    return handler


@pytest.mark.parametrize("route", ROUTES.values(), ids=ROUTES.keys())
@pytest.mark.parametrize("role", ["student", "moderator"])
def test_a_non_admin_account_is_refused_before_any_provider(client, auth_headers, mock_transport, route, role):
    path, body, _ = route
    calls = []
    mock_transport(_backend(calls, role=role))
    res = client.post(path, json=body, headers=auth_headers)
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "admin_only"
    # The refusal comes from this account's profile, and no provider is called.
    assert calls == [("profiles", f"eq.{USER_ID}")]


@pytest.mark.parametrize("route", ROUTES.values(), ids=ROUTES.keys())
def test_an_admin_reaches_the_provider(client, auth_headers, mock_transport, route):
    path, body, provider = route
    calls = []
    mock_transport(_backend(calls, role="admin"))
    res = client.post(path, json=body, headers=auth_headers)
    assert res.status_code == 200
    assert ("provider", provider) in calls


@pytest.mark.parametrize("route", ROUTES.values(), ids=ROUTES.keys())
def test_an_unreadable_profile_is_not_an_admin(client, auth_headers, mock_transport, route):
    path, body, _ = route
    calls = []
    mock_transport(_backend(calls, role="admin", profile_fails=True))
    res = client.post(path, json=body, headers=auth_headers)
    assert res.status_code == 403
    assert calls == [("profiles", f"eq.{USER_ID}")]


@pytest.mark.parametrize("route", ROUTES.values(), ids=ROUTES.keys())
def test_the_routes_still_need_a_session(client, route):
    path, body, _ = route
    assert client.post(path, json=body).status_code == 401


# ── /api/ai/assist: any signed-in account, 10 a minute, bounded input (D2) ────


def _assist(client, headers, **body):
    return client.post("/api/ai/assist", json={"action": "respond", "text": "Give me a hint.", **body}, headers=headers)


def test_assist_is_open_to_a_signed_in_account(client, auth_headers, mock_transport):
    calls = []
    mock_transport(_backend(calls, role="student"))
    res = _assist(client, auth_headers)
    assert res.status_code == 200
    assert res.json()["success"] is True
    assert ("provider", "api.anthropic.com") in calls


def test_assist_allows_five_calls_a_minute_per_account_on_each_machine(client, auth_headers, mock_transport):
    # Review finding (11/12/2026): the limit lives in each machine's memory and Fly runs up to 2 machines, so
    # this test pinned 10 per machine (20 a minute in all). 5 per machine keeps the documented 10 a minute.
    calls = []
    mock_transport(_backend(calls, role="admin"))
    answers = [_assist(client, auth_headers).status_code for _ in range(6)]
    assert answers == [200] * 5 + [429]
    assert calls.count(("provider", "api.anthropic.com")) == 5
    other = {"Authorization": f"Bearer {make_token(user_id='00000000-0000-0000-0000-0000000000f9')}"}
    assert _assist(client, other).status_code == 200


@pytest.mark.parametrize(
    ("field", "size", "status"),
    [("text", 4000, 200), ("text", 4001, 422), ("context", 2000, 200), ("context", 2001, 422),
     ("field", 100, 200), ("field", 101, 422), ("targetLanguage", 40, 200), ("targetLanguage", 41, 422)],
)
def test_assist_input_is_capped(client, auth_headers, mock_transport, field, size, status):
    calls = []
    mock_transport(_backend(calls))
    res = _assist(client, auth_headers, **{field: "a" * size})
    assert res.status_code == status
    assert (("provider", "api.anthropic.com") in calls) is (status == 200)


@pytest.mark.parametrize(("field", "size", "status"), [("text", 4001, 200), ("context", 2001, 200), ("text", 20001, 422)])
def test_an_admin_s_assist_has_no_learner_size_cap(client, auth_headers, mock_transport, field, size, status):
    # Review suggestion (11/12/2026): the learners' cap does not apply to admins; the old 20,000 still does.
    calls = []
    mock_transport(_backend(calls, role="admin"))
    res = _assist(client, auth_headers, **{field: "a" * size})
    assert res.status_code == status
    assert (("provider", "api.anthropic.com") in calls) is (status == 200)


def test_assist_still_needs_a_session(client):
    assert client.post("/api/ai/assist", json={"action": "respond", "text": "hi"}).status_code == 401
