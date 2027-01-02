"""One language per subscription (flueai-app docs/specs/2026-12-29-curso-de-espanhol, ticket 10; ADR 0008).
Seam: the authenticated routes, with Supabase, Google and OpenAI faked at the HTTP boundary. The rule itself (what a
live plan is, twelve months, two switches at once) lives in the database: flueai supabase/tests/subscription_language.*"""
import json

import httpx
import pytest

from tests.test_app_progress_spanish import STORED, _put, _spanish
from tests.test_app_progress_spanish import _account as _progress
from tests.test_plantao import USER_ID, _plantao, _summary_backend, _summary_body
from tests.test_plantao_gemini import _backend, _env
from tests.test_plantao_tracking import _with_table

PROFILE = "/api/users/me/profile"
SUBSCRIPTION = "/api/users/me/subscription"
SWITCH = "/api/users/me/subscription/language"
NEXT = "2027-12-30T15:00:00+00:00"
LOCKED = {"locked": True, "changesLeft": 1, "nextChangeAt": None}
USED = {"locked": True, "changesLeft": 0, "nextChangeAt": NEXT}
FREE = {"locked": False, "changesLeft": 1, "nextChangeAt": None}


@pytest.fixture(autouse=True)
def lock_on(monkeypatch):
    _env(monkeypatch, SUBSCRIPTION_LANGUAGE_LOCK_ENABLED="true", SPANISH_ENABLED="true")


class Account:
    """The account at Supabase, with the two functions of the migration. `down`: they answer 503, or raise.
    `trigger`: the database's own lock is on."""

    def __init__(self, course="es", state=LOCKED, *, rest=None, down=False, trigger=True):
        self.profile = {"id": USER_ID, "target_language": course, "explanation_language": "pt", "full_name": "Ana"}
        self.state, self.rest, self.down, self.trigger = dict(state), rest, down, trigger
        self.asked: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/rpc/subscription_language_state"):
            return self._rpc(request, lambda _: self._answer())
        if path.endswith("/rpc/switch_subscription_language"):
            return self._rpc(request, self._switch)
        if path.endswith("/rest/v1/profiles") and (self.rest is None or request.method == "PATCH"):
            if request.method == "PATCH":
                values = json.loads(request.content)
                course = values.get("target_language", self.profile["target_language"])
                if self.trigger and self.state["locked"] and course != self.profile["target_language"]:
                    return httpx.Response(403, json={
                        "code": "42501", "details": None, "hint": None, "message": "subscription_language_locked"})
                self.profile.update(values)
                return httpx.Response(204)
            return httpx.Response(200, json=[self.profile])
        if self.rest:
            return self.rest(request)
        if path.endswith(("/stripe_subscriptions", "/app_store_subscriptions")):
            rows = [{"status": "active", "plan_name": "pro_monthly"}] if self.state["locked"] and "stripe" in path else []
            return httpx.Response(200, json=rows)
        raise AssertionError(f"unexpected call: {request.method} {path}")

    def _rpc(self, request, answer):
        params = json.loads(request.content)
        assert params["p_user_id"] == USER_ID
        self.asked.append(request.url.path.rsplit("/", 1)[1])
        if isinstance(self.down, Exception):
            raise self.down
        if self.down:
            return httpx.Response(503, json={"message": "relation private.secret does not exist"})
        return httpx.Response(200, json=answer(params))

    def _answer(self):
        return {"language": self.profile["target_language"], **self.state}

    def _switch(self, params):
        wanted = params["p_language"]
        if wanted != self.profile["target_language"]:
            if self.state["locked"] and not self.state["changesLeft"]:
                return {**self._answer(), "switched": False}
            if self.state["locked"]:
                self.state.update(changesLeft=0, nextChangeAt=NEXT)
            self.profile["target_language"] = wanted
        return {**self._answer(), "switched": True}


DOWN = pytest.mark.parametrize("down", [True, httpx.ReadTimeout("slow")], ids=["error", "timeout"])


def _refusal(res, status, language, requested, left, next_change=None):
    assert res.status_code == status, res.text
    detail = res.json()["detail"]
    assert detail.pop("message")
    assert detail == {
        "code": "subscription_language_locked", "language": language, "requestedLanguage": requested,
        "changesLeft": left, "nextChangeAt": next_change,
    }


# ── The profile ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("state", "left", "next_change"), [(LOCKED, 1, None), (USED, 0, NEXT)])
def test_a_subscriber_does_not_change_the_course_in_the_profile(
    client, auth_headers, mock_transport, state, left, next_change,
):
    account = Account("es", state)
    mock_transport(account)
    res = client.patch(PROFILE, json={"targetLanguage": "en", "explanationLanguage": "pt"}, headers=auth_headers)
    _refusal(res, 409, "es", "en", left, next_change)
    assert account.profile["target_language"] == "es"


def test_a_subscriber_saves_the_rest_of_the_profile_with_the_same_course(client, auth_headers, mock_transport):
    # The site sends the course with every save.
    account = Account("es")
    mock_transport(account)
    res = client.patch(PROFILE, json={"fullName": "Bia", "targetLanguage": "es"}, headers=auth_headers)
    assert res.status_code == 200 and res.json()["fullName"] == "Bia"


@pytest.mark.parametrize("course", ["en", "pt"])
def test_an_account_without_a_live_plan_changes_course_freely(client, auth_headers, mock_transport, course):
    mock_transport(Account("es", FREE))
    res = client.patch(PROFILE, json={"targetLanguage": course}, headers=auth_headers)
    assert res.status_code == 200 and res.json()["targetLanguage"] == course


def test_the_database_refusal_is_told_as_the_lock(client, auth_headers, mock_transport, monkeypatch):
    # The plan arrived between the check and the write, or this server still has the lock off.
    _env(monkeypatch, SUBSCRIPTION_LANGUAGE_LOCK_ENABLED="false")
    account = Account("es")
    mock_transport(account)
    _refusal(client.patch(PROFILE, json={"targetLanguage": "en"}, headers=auth_headers), 409, "es", "en", 1)


@DOWN
def test_an_unreadable_plan_changes_nothing(client, auth_headers, mock_transport, down):
    account = Account("es", FREE, down=down)
    mock_transport(account)
    for res in (client.patch(PROFILE, json={"targetLanguage": "en"}, headers=auth_headers),
                client.post(SWITCH, json={"language": "en"}, headers=auth_headers)):
        assert res.status_code == 503 and "private" not in res.text
        assert res.headers["cache-control"] == "private, no-store"
    assert account.profile["target_language"] == "es"


# ── The switch ────────────────────────────────────────────────────────────────


def test_a_subscriber_switches_once_and_then_reads_when_the_next_one_comes(client, auth_headers, mock_transport):
    account = Account("es")
    mock_transport(account)
    done = {"language": "en", "languageLocked": True, "languageChangesLeft": 0, "languageNextChangeAt": NEXT}
    for _ in range(2):  # the app resends after a lost answer
        res = client.post(SWITCH, json={"language": "en"}, headers=auth_headers)
        assert res.status_code == 200 and res.json() == done
        assert res.headers["cache-control"] == "private, no-store"
    _refusal(client.post(SWITCH, json={"language": "pt"}, headers=auth_headers), 409, "en", "pt", 0, NEXT)
    assert account.profile["target_language"] == "en"


def test_the_subscription_tells_the_language_of_the_plan(client, auth_headers, mock_transport):
    mock_transport(Account("es", USED))
    data = client.get(SUBSCRIPTION, headers=auth_headers).json()
    assert data["isSubscribed"] is True and data["planLevel"] == "pro_monthly"
    assert [data[k] for k in ("language", "languageLocked", "languageChangesLeft", "languageNextChangeAt")] == ["es", True, 0, NEXT]


def test_a_free_account_switches_through_the_same_route(client, auth_headers, mock_transport):
    mock_transport(Account("es", FREE))
    res = client.post(SWITCH, json={"language": "pt"}, headers=auth_headers)
    assert res.status_code == 200
    assert res.json() == {"language": "pt", "languageLocked": False, "languageChangesLeft": 1, "languageNextChangeAt": None}


@pytest.mark.parametrize("lock", ["true", "false"])
def test_no_switch_to_spanish_while_it_is_off(client, auth_headers, mock_transport, monkeypatch, lock):
    _env(monkeypatch, SPANISH_ENABLED="false", SUBSCRIPTION_LANGUAGE_LOCK_ENABLED=lock)
    account = Account("en", trigger=False)
    mock_transport(account)
    res = client.post(SWITCH, json={"language": "es"}, headers=auth_headers)
    assert res.status_code == 409 and res.json()["detail"]["code"] == "course_unavailable"
    assert account.profile["target_language"] == "en" and account.state["changesLeft"] == 1


@pytest.mark.parametrize("lock", ["true", "false"])
def test_a_pilot_account_switches_to_spanish_while_it_is_off_for_the_others(client, auth_headers, mock_transport, monkeypatch, lock):
    _env(monkeypatch, SPANISH_ENABLED="false", SPANISH_USER_IDS=USER_ID, SUBSCRIPTION_LANGUAGE_LOCK_ENABLED=lock)
    account = Account("en", trigger=False)
    mock_transport(account)
    assert client.post(SWITCH, json={"language": "es"}, headers=auth_headers).status_code == 200
    assert account.profile["target_language"] == "es"


def test_an_unknown_language_is_not_a_switch(client, auth_headers, mock_transport):
    account = Account("es")
    mock_transport(account)
    assert client.post(SWITCH, json={"language": "fr"}, headers=auth_headers).status_code == 422
    assert client.post(SWITCH, json={"language": "en"}).status_code == 401
    assert not account.asked


def test_with_the_lock_off_nothing_changes_and_no_function_is_called(client, auth_headers, mock_transport, monkeypatch):
    # Before the migration the functions do not exist.
    _env(monkeypatch, SUBSCRIPTION_LANGUAGE_LOCK_ENABLED="false")
    account = Account("es", trigger=False)
    mock_transport(account)
    data = client.get(SUBSCRIPTION, headers=auth_headers).json()
    assert data["isSubscribed"] is True and data["languageLocked"] is False
    assert client.patch(PROFILE, json={"targetLanguage": "en"}, headers=auth_headers).json()["targetLanguage"] == "en"
    res = client.post(SWITCH, json={"language": "pt"}, headers=auth_headers)
    assert res.status_code == 200 and res.json()["language"] == "pt" and res.json()["languageLocked"] is False
    assert account.profile["explanation_language"] == "en"  # Portuguese is taught in English
    assert not account.asked


# ── The voice and the challenge ───────────────────────────────────────────────


def _plantao_in(client, auth_headers, language, **form):
    body = {"mode": "plantao", "studentName": "Ana", "voice": "marin",
            "plantao": _plantao(targetLanguage=language, language=language, **form)}
    return client.post("/api/realtime/session", json=body, headers=auth_headers)


def _voice(mock_transport, state=LOCKED, *, rows=None, **account):
    calls = []
    rows = [] if rows is None else rows
    mock_transport(Account("es", state, rest=_with_table(rows, _backend(calls)), **account))
    return calls, rows


@pytest.mark.parametrize("form", [{}, {"resume": True}, {"openaiOnly": True}], ids=["new", "resume", "reserve"])
def test_no_plantao_opens_in_another_language_than_the_plan(client, auth_headers, mock_transport, form):
    # `resume` and `openaiOnly` come from the app: they open no door for a session the server never saw.
    calls, rows = _voice(mock_transport)
    _refusal(_plantao_in(client, auth_headers, "en", **form), 403, "es", "en", 1)
    assert not calls and not rows


def test_an_older_app_that_names_no_language_opens_only_an_english_plan(client, auth_headers, mock_transport):
    # The apps before the language of the conversation send no targetLanguage: their Plantão is in English.
    body = {"mode": "plantao", "studentName": "Ana", "voice": "marin", "plantao": _plantao()}
    assert "targetLanguage" not in body["plantao"]
    calls, rows = _voice(mock_transport)
    _refusal(client.post("/api/realtime/session", json=body, headers=auth_headers), 403, "es", "en", 1)
    assert not calls and not rows
    mock_transport(Account("en", rest=_with_table([], _backend([]))))
    assert client.post("/api/realtime/session", json=body, headers=auth_headers).status_code == 200


def test_the_plantao_opens_in_the_language_of_the_plan(client, auth_headers, mock_transport):
    _voice(mock_transport)
    assert _plantao_in(client, auth_headers, "es").status_code == 200


def test_without_a_live_plan_the_plantao_opens_in_any_language(client, auth_headers, mock_transport):
    _voice(mock_transport, FREE)
    assert _plantao_in(client, auth_headers, "en").status_code == 200


@pytest.mark.parametrize("form", [{"resume": True}, {"openaiOnly": True}], ids=["resume", "reserve"])
def test_a_plantao_already_open_goes_on_after_the_switch(client, auth_headers, mock_transport, form):
    # It began in English; on another phone the plan became Spanish; then the call dropped.
    rows = []
    _voice(mock_transport, FREE, rows=rows)
    assert _plantao_in(client, auth_headers, "en").status_code == 200
    _voice(mock_transport, USED, rows=rows)
    assert _plantao_in(client, auth_headers, "en", **form).status_code == 200


def test_the_summary_of_an_open_plantao_is_saved_after_the_switch(client, auth_headers, mock_transport):
    store = []
    account = Account("es", USED, rest=_summary_backend(store, plan_level="pro_monthly"))
    mock_transport(account)
    res = client.post("/api/plantao/summaries", json=_summary_body(targetLanguage="en"), headers=auth_headers)
    assert res.status_code == 200, res.text
    assert len(store) == 1 and not account.asked


def test_the_end_of_an_open_plantao_is_never_refused(client, auth_headers, mock_transport):
    account = Account("es", USED, rest=_with_table([], _backend([])))
    mock_transport(account)
    for path in ("/api/plantao/history", "/api/plantao/context"):
        assert client.get(path + "?targetLanguage=en", headers=auth_headers).status_code == 200
    beat = {"sessionId": _plantao()["sessionId"], "deltaSeconds": 15, "heartbeatId": "00000000-0000-4000-8000-0000000000aa"}
    assert client.post("/api/plantao/heartbeat", headers=auth_headers, json=beat).status_code == 200
    assert not account.asked


@DOWN
def test_an_unreadable_plan_opens_no_plantao(client, auth_headers, mock_transport, down):
    calls, _ = _voice(mock_transport, down=down)
    res = _plantao_in(client, auth_headers, "es")
    assert res.status_code == 503 and res.json()["detail"]["code"] == "plantao_unavailable"
    assert not calls


@pytest.mark.parametrize(("state", "language", "status"), [(LOCKED, "en", 403), (LOCKED, "es", 200), (FREE, "en", 200)])
def test_the_lesson_by_voice_follows_the_plan(client, auth_headers, mock_transport, state, language, status):
    calls, _ = _voice(mock_transport, state)
    res = client.post("/api/realtime/session", headers=auth_headers,
                      json={"mode": "lesson", "language": language, "lessonId": "beginner-01"})
    assert res.status_code == status, res.text
    if status == 403:
        _refusal(res, 403, "es", "en", 1)
        assert not calls


@DOWN
def test_an_unreadable_plan_still_opens_the_lesson(client, auth_headers, mock_transport, down):
    # As every other check of a lesson: the student does not lose the class to a slow database.
    _voice(mock_transport, down=down)
    res = client.post("/api/realtime/session", headers=auth_headers,
                      json={"mode": "lesson", "language": "en", "lessonId": "beginner-01"})
    assert res.status_code == 200, res.text


@DOWN
def test_an_unreadable_plan_opens_no_challenge(client, auth_headers, mock_transport, down):
    mock_transport(Account("es", down=down))
    res = client.post("/api/revenuecat/wallet/challenge?targetLanguage=en", headers=auth_headers)
    assert res.status_code == 503 and "private" not in res.text
    assert res.headers["cache-control"] == "private, no-store"


def test_the_challenge_follows_the_plan_and_an_answer_is_never_refused(client, auth_headers, mock_transport, monkeypatch):
    from app.services import plantao_purchases as purchases

    monkeypatch.setattr(purchases.plantao_wallet, "enabled", lambda: True)
    served = []

    async def serve(name, params):
        served.append(params)
        return {"complete": True}

    monkeypatch.setattr(purchases, "_call", serve)
    account = Account("es")
    mock_transport(account)
    quiz = "/api/revenuecat/wallet/challenge"
    _refusal(client.post(quiz + "?targetLanguage=en", headers=auth_headers), 403, "es", "en", 1)
    assert not served
    assert client.post(quiz + "?targetLanguage=es", headers=auth_headers).status_code == 200
    account.asked.clear()
    answer = {"id": "00000000-0000-4000-8000-0000000000aa", "answers": [0, 0, 0, 0, 0]}
    assert client.post("/api/revenuecat/wallet/answer", json=answer, headers=auth_headers).status_code == 200
    assert not account.asked


def test_a_result_already_made_is_saved_whatever_the_plan(client, auth_headers, mock_transport):
    # The app drops for good a result refused with 409 or 422.
    sent = []
    account = Account("en", USED, rest=_progress(rpc={"replayed": False, "result": STORED}, sent=sent))
    mock_transport(account)
    assert _put(client, auth_headers, _spanish()).status_code == 200
    assert len(sent) == 1 and not account.asked
