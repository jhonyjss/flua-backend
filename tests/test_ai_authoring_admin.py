"""The site's AI authoring routes are for admins only (flueai-app docs/specs/2026-12-11-seguranca-voz-e-contas.md,
ticket A2). Seam: the four /api/ai routes, with Supabase, Anthropic and Replicate faked at the HTTP boundary."""
import json

import httpx
import pytest

from tests.test_plantao import USER_ID

ROUTES = {
    "assist": ("/api/ai/assist", {"action": "improve", "text": "Olá, turma"}, "api.anthropic.com"),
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
