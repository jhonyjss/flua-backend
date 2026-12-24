"""The free perks are the person's, not the account's (flueai-app docs/specs/2026-12-11-seguranca-voz-e-contas.md,
ticket A3): the Minutos grátis do Plantão and the trial lessons are kept by an HMAC of the normalized e-mail, so
another account of the same mailbox, or a recreated account, gets none again. Seam: POST /api/realtime/session
(and GET /api/plantao/context), with Supabase and OpenAI faked at the HTTP boundary."""
import hashlib
import hmac
import json

import httpx
import pytest

from app.core.config import get_settings
from tests.conftest import make_token
from tests.test_guided_lesson import LESSON, TAKEN, _body
from tests.test_guided_lesson import _backend as _guided_backend
from tests.test_plantao import USER_ID, _plantao, _session_backend

SECRET = "perk-test-secret"  # conftest's PERK_IDENTITY_SECRET
# The Plantão fakes keep one account (USER_ID) with no rows of its own unless a test gives them: a new or
# recreated account of the person. The trial fakes use another id, which they answer for.
NEW_ACCOUNT = "00000000-0000-0000-0000-0000000000f1"


def _key(normalized_email: str) -> str:
    """The person's key, from an e-mail normalized by hand as the spec says."""
    return hmac.new(SECRET.encode(), normalized_email.encode(), hashlib.sha256).hexdigest()


def _account_key(user_id: str) -> str:
    """The key of an account on PERK_EXEMPT_USER_IDS: the account is its own person."""
    return hmac.new(SECRET.encode(), f"account:{user_id}".encode(), hashlib.sha256).hexdigest()


def _as(email: str, user_id: str = USER_ID) -> dict:
    return {"Authorization": f"Bearer {make_token(user_id=user_id, email=email)}"}


def _start(client, headers):
    body = {"mode": "plantao", "studentName": "Ana", "voice": "marin", "plantao": _plantao()}
    return client.post("/api/realtime/session", json=body, headers=headers)


def _kinds(calls):
    return [kind for kind, _ in calls]


# The same person as ana@gmail.com: case, "+tag", Gmail dots, and Googlemail.
SAME_PERSON = ["ana@gmail.com", "Ana@Gmail.com", "ana+plantao@gmail.com", "a.n.a@gmail.com", "a.na+x@googlemail.com"]


# ── Minutos grátis do Plantão ─────────────────────────────────────────────────


@pytest.mark.parametrize("email", SAME_PERSON)
def test_another_account_of_the_same_person_gets_no_free_plantao(client, mock_transport, email):
    calls = []
    people = {_key("ana@gmail.com"): {"seconds": 300, "lessons": []}}
    mock_transport(_session_backend(people=people, calls=calls))
    res = _start(client, _as(email))
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "plantao_free_minutes_exhausted"
    assert calls == []


@pytest.mark.parametrize(
    ("email", "spent_by"),
    [("anab@gmail.com", "ana@gmail.com"), ("ana@outlook.com", "ana@gmail.com"), ("a.na@outlook.com", "ana@outlook.com")],
    ids=["other-gmail", "other-domain", "dots-outside-gmail"],
)
def test_another_person_keeps_the_free_minutes(client, mock_transport, email, spent_by):
    # Dots count outside Gmail: a.na@outlook.com is not ana@outlook.com.
    calls = []
    mock_transport(_session_backend(people={_key(spent_by): {"seconds": 300, "lessons": []}}, calls=calls))
    assert _start(client, _as(email)).status_code == 200
    assert _kinds(calls) == ["moderation", "openai"]


def test_the_free_minutes_spent_count_for_the_person(client, mock_transport):
    people = {}
    mock_transport(_session_backend(people=people, free_consumed=210))
    assert _start(client, _as("ana+um@gmail.com")).status_code == 200
    # 90 s left on that account were reserved, and the person has now spent the whole 300.
    assert people == {_key("ana@gmail.com"): {"seconds": 300, "lessons": []}}
    # Another account of the person, with no free seconds spent on it.
    mock_transport(_session_backend(people=people))
    other = client.get("/api/plantao/context", headers=_as("a.n.a@gmail.com"))
    assert other.json()["freeSecondsRemaining"] == 0
    assert other.json()["destination"] == "plans"


def test_a_recreated_account_sees_the_person_s_spent_minutes(client, mock_transport):
    # The deleted account's rows went with it; the person's row has no link to any account and stays.
    mock_transport(_session_backend(people={_key("ana@gmail.com"): {"seconds": 75, "lessons": []}}))
    ctx = client.get("/api/plantao/context", headers=_as("ana@gmail.com"))
    assert ctx.json()["freeSecondsRemaining"] == 225


def test_an_account_s_own_old_spending_still_counts(client, mock_transport):
    # Spent before the registry existed: on the account's row only.
    calls = []
    mock_transport(_session_backend(people={}, free_consumed=2100, calls=calls))
    res = _start(client, _as("ana@gmail.com"))
    assert res.status_code == 403
    assert calls == []


def test_subscribers_never_read_the_registry(client, mock_transport, monkeypatch):
    monkeypatch.setenv("PERK_IDENTITY_SECRET", "")
    get_settings.cache_clear()
    reads = []
    rest = _session_backend(plan_level="pro_monthly")

    def handler(request):
        if "free_perks_by_person" in request.url.path:
            reads.append(request)
        return rest(request)

    mock_transport(handler)
    assert _start(client, _as("ana@gmail.com")).status_code == 200
    assert reads == []


# ── Without the secret or the e-mail: no free perk (fail closed) ──────────────


@pytest.mark.parametrize(("secret", "email"), [("", "ana@gmail.com"), (SECRET, ""), (SECRET, "+tag@gmail.com")],
                         ids=["no-secret", "no-email", "empty-mailbox"])
def test_without_a_person_key_the_free_plantao_opens_nothing(client, mock_transport, monkeypatch, caplog, secret, email):
    monkeypatch.setenv("PERK_IDENTITY_SECRET", secret)
    get_settings.cache_clear()
    calls = []
    mock_transport(_session_backend(people={}, calls=calls))
    with caplog.at_level("WARNING"):
        res = _start(client, _as(email))
    assert res.status_code == 503
    assert res.json()["detail"]["code"] == "plantao_unavailable"
    assert calls == []
    assert "free perks: no person key" in caplog.text
    assert "ana@gmail.com" not in caplog.text


@pytest.mark.parametrize(("secret", "email"), [("", "ana@gmail.com"), (SECRET, "")], ids=["no-secret", "no-email"])
def test_without_a_person_key_the_plantao_button_goes_to_plans(client, mock_transport, monkeypatch, caplog, secret, email):
    # Review suggestion (11/12/2026): the context answered 503 here; with no person key there is no free time.
    monkeypatch.setenv("PERK_IDENTITY_SECRET", secret)
    get_settings.cache_clear()
    mock_transport(_session_backend(people={}))
    with caplog.at_level("WARNING"):
        res = client.get("/api/plantao/context", headers=_as(email))
    assert res.status_code == 200
    assert res.json() == {"destination": "plans", "freeSecondsRemaining": 0, "monthSecondsRemaining": None,
                          "lastLevel": None, "lastTopic": None, "lastTopics": [], "targetLanguage": "en"}
    assert "free perks: no person key" in caplog.text


# ── Accounts on PERK_EXEMPT_USER_IDS (owner's decision E1, 11/12/2026: the stores' review accounts) ──────────


def _exempt(monkeypatch, ids: str):
    monkeypatch.setenv("PERK_EXEMPT_USER_IDS", ids)
    get_settings.cache_clear()


def test_an_exempt_account_is_its_own_person_for_the_plantao(client, mock_transport, monkeypatch):
    # The review accounts are "+" addresses of the owner's Gmail: without the exemption they share his free minutes.
    _exempt(monkeypatch, f" other-id , {USER_ID.upper()} ")
    people = {_key("jhonyjss@gmail.com"): {"seconds": 300, "lessons": []}}
    calls = []
    mock_transport(_session_backend(people=people, calls=calls))
    assert _start(client, _as("jhony.jss+appreview2@gmail.com")).status_code == 200
    assert _kinds(calls) == ["moderation", "openai"]
    assert people == {_key("jhonyjss@gmail.com"): {"seconds": 300, "lessons": []},
                      _account_key(USER_ID): {"seconds": 300, "lessons": []}}


def test_an_account_off_the_exemption_list_still_shares_the_person(client, mock_transport, monkeypatch):
    _exempt(monkeypatch, "00000000-0000-0000-0000-0000000000aa")
    calls = []
    mock_transport(_session_backend(people={_key("jhonyjss@gmail.com"): {"seconds": 300, "lessons": []}}, calls=calls))
    res = _start(client, _as("jhony.jss+appreview2@gmail.com"))
    assert res.status_code == 403
    assert calls == []


def test_an_exempt_account_has_its_own_trials(client, mock_transport, monkeypatch):
    _exempt(monkeypatch, NEW_ACCOUNT)
    people = {_key("jhonyjss@gmail.com"): {"seconds": 0, "lessons": list(TAKEN)}}
    calls = []
    mock_transport(_trials_backend(people, calls=calls))
    res = client.post("/api/realtime/session", json=_body(), headers=_as("jhony.jss+appreview2@gmail.com", NEW_ACCOUNT))
    assert res.status_code == 200
    assert calls[0][1]["p_identity"] == _account_key(NEW_ACCOUNT)


# ── Trial lessons ─────────────────────────────────────────────────────────────


def _trials_backend(people: dict, *, account_lessons=(), calls=None, claim_answer=None):
    """The guided-lesson backend with claim_guided_lesson_trial_slot as the SQL does it with p_identity
    (flueai migration 20261211_free_registry_by_person): the account's trials and the person's count together;
    only a lesson this account took is resumed (the lesson time is the account's, so resuming another account's
    trial would start its 10 minutes again); a lesson taken on another account is refused; a new one is taken
    while there are fewer than p_limit. `claim_answer` replaces the answer (a malformed one)."""
    log = calls if calls is not None else []
    account = list(account_lessons)
    rest = _guided_backend(calls=log)

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/rpc/claim_guided_lesson_trial_slot"):
            body = json.loads(request.content)
            log.append(("claim", body))
            person = people.setdefault(body["p_identity"], {"seconds": 0, "lessons": []})
            lessons = account + [lesson for lesson in person["lessons"] if lesson not in account]
            lesson = body["p_lesson_id"]
            granted = lesson in account or (lesson not in lessons and len(lessons) < body["p_limit"])
            if granted and lesson not in account:
                account.append(lesson)
                lessons.append(lesson)
            person["lessons"] = lessons
            answer = {"granted": granted, "lessonIds": lessons, "accountLessonIds": list(account)}
            return httpx.Response(200, json=answer if claim_answer is None else claim_answer)
        if "guided_lesson_trials" in path:
            return httpx.Response(200, json=[{"lesson_id": lesson} for lesson in account])
        if "free_perks_by_person" in path:
            key = request.url.params.get("person_key", "").removeprefix("eq.")
            row = people.get(key)
            return httpx.Response(200, json=[{"person_key": key, "plantao_free_seconds": row["seconds"],
                                              "trial_lesson_ids": row["lessons"]}] if row else [])
        return rest(request)

    return handler


def test_another_account_of_the_same_person_has_no_trial_left(client, mock_transport):
    calls = []
    people = {_key("ana@gmail.com"): {"seconds": 0, "lessons": list(TAKEN)}}
    mock_transport(_trials_backend(people, calls=calls))
    res = client.post("/api/realtime/session", json=_body(), headers=_as("a.n.a+2@gmail.com", NEW_ACCOUNT))
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "guided_trial_used"
    assert res.json()["detail"]["trialsUsed"] == 3
    assert _kinds(calls) == ["claim"]
    assert calls[0][1] == {"p_user_id": NEW_ACCOUNT, "p_lesson_id": LESSON, "p_limit": 3,
                           "p_identity": _key("ana@gmail.com")}


def test_another_account_cannot_resume_a_trial_taken_on_another_account(client, mock_transport):
    # Review blocker (11/12/2026): this test pinned the person's trial resumed on a recreated account, which
    # started that lesson's 10 minutes again (the lesson time is per account). It is refused now.
    calls = []
    people = {_key("ana@gmail.com"): {"seconds": 0, "lessons": [TAKEN[0], LESSON]}}
    mock_transport(_trials_backend(people, calls=calls))
    res = client.post("/api/realtime/session", json=_body(), headers=_as("ana@gmail.com", NEW_ACCOUNT))
    assert res.status_code == 403
    assert res.json()["detail"] == {
        "code": "guided_trial_used",
        "message": "Aulas com a Flua são para assinantes. Esta aula de teste já foi feita com este e-mail.",
        "trialLessonId": LESSON,
        "trialsUsed": 2,
        "trialLimit": 3,
    }
    assert _kinds(calls) == ["claim"]


def test_another_account_takes_a_new_trial_while_the_person_has_some_left(client, mock_transport):
    calls = []
    people = {_key("ana@gmail.com"): {"seconds": 0, "lessons": TAKEN[:2]}}
    mock_transport(_trials_backend(people, calls=calls))
    res = client.post("/api/realtime/session", json=_body(), headers=_as("ana+3@gmail.com", NEW_ACCOUNT))
    assert res.status_code == 200
    assert people[_key("ana@gmail.com")]["lessons"] == [*TAKEN[:2], LESSON]


def test_an_account_resumes_its_own_trial(client, mock_transport):
    calls = []
    people = {_key("ana@gmail.com"): {"seconds": 0, "lessons": list(TAKEN)}}
    mock_transport(_trials_backend(people, account_lessons=[TAKEN[1]], calls=calls))
    body = _body(lessonId=TAKEN[1])
    res = client.post("/api/realtime/session", json=body, headers=_as("ana@gmail.com", NEW_ACCOUNT))
    assert res.status_code == 200
    assert _kinds(calls) == ["claim", "openai"]


def test_a_claim_without_the_account_s_own_trials_gives_no_lesson(client, mock_transport):
    # The answer must say which trials are this account's: without it the resume rule cannot be checked.
    calls = []
    mock_transport(_trials_backend({}, calls=calls, claim_answer={"granted": True, "lessonIds": [LESSON]}))
    res = client.post("/api/realtime/session", json=_body(), headers=_as("bia@test.dev", NEW_ACCOUNT))
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "guided_lesson_unavailable"
    assert _kinds(calls) == ["claim"]


def test_a_new_person_takes_a_trial_kept_for_the_person(client, mock_transport):
    people = {}
    mock_transport(_trials_backend(people))
    res = client.post("/api/realtime/session", json=_body(), headers=_as("bia@test.dev", NEW_ACCOUNT))
    assert res.status_code == 200
    assert people == {_key("bia@test.dev"): {"seconds": 0, "lessons": [LESSON]}}


def test_the_lesson_screen_shows_the_person_s_trials(client, mock_transport):
    people = {_key("ana@gmail.com"): {"seconds": 0, "lessons": list(TAKEN)}}
    mock_transport(_trials_backend(people))
    res = client.get("/api/users/me/guided-lesson/access", params={"lessonId": LESSON}, headers=_as("ana+b@gmail.com", NEW_ACCOUNT))
    assert res.json() == {"canStart": False, "reason": "trial_used", "trialLessonId": TAKEN[-1], "trialsUsed": 3,
                          "trialLimit": 3}


def test_the_lesson_screen_does_not_offer_another_account_s_trial(client, mock_transport):
    people = {_key("ana@gmail.com"): {"seconds": 0, "lessons": [LESSON]}}
    mock_transport(_trials_backend(people))
    access = client.get("/api/users/me/guided-lesson/access", params={"lessonId": LESSON}, headers=_as("ana@gmail.com", NEW_ACCOUNT))
    assert access.json() == {"canStart": False, "reason": "trial_used", "trialLessonId": LESSON, "trialsUsed": 1,
                             "trialLimit": 3}
    other = client.get("/api/users/me/guided-lesson/access", params={"lessonId": TAKEN[0]}, headers=_as("ana@gmail.com", NEW_ACCOUNT))
    assert other.json()["reason"] == "trial_available"


def test_without_the_secret_no_trial_is_taken(client, mock_transport, monkeypatch):
    monkeypatch.setenv("PERK_IDENTITY_SECRET", "")
    get_settings.cache_clear()
    calls = []
    mock_transport(_trials_backend({}, calls=calls))
    res = client.post("/api/realtime/session", json=_body(), headers=_as("ana@gmail.com", NEW_ACCOUNT))
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "guided_lesson_unavailable"
    assert calls == []
