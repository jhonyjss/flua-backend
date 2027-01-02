"""The Spanish trail on the account (flueai-app docs/specs/2026-12-29-curso-de-espanhol.md, ticket 04): its own
manifest, trail and review, next to the English ones. XP, streak and achievements belong to the account."""
import json

import httpx
import pytest

from tests.test_app_progress import (  # noqa: F401
    LESSON_1,
    PROFILE,
    SESSION,
    STORED,
    USER,
    _lesson,
    _put,
    fixed_day,
)

SUMMARY = "/api/users/me/summary"
DUE = "/api/users/me/concepts/due"
SPANISH_TRAIL = [
    "es-fund-u1-l1", "es-fund-u1-l2", "es-fund-u1-l3", "es-fund-u1-l4", "es-fund-u1-cp",
    "es-fund-u2-l1", "es-fund-u2-l2", "es-fund-u2-l3", "es-fund-u2-l4", "es-fund-u2-cp",
]
SPANISH_CONCEPTS = ["es-c-hola", "es-c-me-llamo", "es-c-adios", "es-c-como-te-llamas", "es-c-mucho-gusto"]


def _spanish(**patch):
    return _lesson(**{
        "contentVersion": "es-1",
        "activityId": "es-fund-u1-l1",
        # e3 wrong first ("Mi llamo Ana"), then right: 7 of 8.
        "attempts": [{"exerciseId": "es-fund-u1-l1-e3", "conceptId": "es-c-me-llamo", "correct": False}]
        + [{"exerciseId": f"es-fund-u1-l1-e{n}", "conceptId": "es-c-hola", "correct": True} for n in range(1, 9)],
        **patch,
    })


def _account(*, rpc=None, sent=None, due=(), done=()):
    """An account that studies both courses. The database filters as PostgREST does, by the operators it receives."""
    def matches(value: str, operator: str | None) -> bool:
        return {
            None: True, "like.es-*": value.startswith("es-"), "not.like.es-*": not value.startswith("es-"),
        }[operator]

    def handler(request: httpx.Request) -> httpx.Response:
        path, params = request.url.path, dict(request.url.params)
        if path.endswith("/rpc/finish_app_session"):
            (sent if sent is not None else []).append(json.loads(request.content))
            return httpx.Response(200, json=rpc)
        rows: list[dict] = []
        if path.endswith("/profiles"):
            rows = [PROFILE]
        elif path.endswith("/concept_reviews"):
            rows = [{"concept_id": c, "due_day": "2026-10-15", "stage": 0} for c in due
                    if matches(c, params.get("concept_id"))]
        elif path.endswith("/track_completions"):
            rows = [{"activity_id": a} for track, a in done if params["track"] == f"eq.{track}"]
        return httpx.Response(200, json=rows)

    return handler


def test_a_spanish_lesson_is_recorded_on_its_own_trail(client, auth_headers, mock_transport):
    sent = []
    result = {**STORED, "unlockedActivityId": "es-fund-u1-l2"}
    mock_transport(_account(rpc={"replayed": False, "result": result}, sent=sent, done=[("spanish", "es-fund-u1-l1")]))
    res = _put(client, auth_headers, _spanish())
    assert res.status_code == 200
    assert res.json()["result"]["xpAwarded"] == 20
    assert res.json()["summary"]["tracks"]["spanish"] == {
        "completedActivityIds": ["es-fund-u1-l1"], "currentActivityId": "es-fund-u1-l2",
    }
    assert len(sent) == 1
    assert sent[0]["p_user_id"] == USER
    assert sent[0]["p_session_id"] == SESSION
    assert sent[0]["p_track"] == "spanish"
    assert sent[0]["p_order"] == SPANISH_TRAIL
    assert sent[0]["p_concepts"] == SPANISH_CONCEPTS
    assert (sent[0]["p_first_try_correct"], sent[0]["p_main_total"]) == (7, 8)


def _checkpoint(unit):
    """All ten questions of the unit's checkpoint, right at the first try."""
    return _spanish(activityId=f"es-fund-u{unit}-cp", kind="checkpoint", attempts=[
        {"exerciseId": f"es-fund-u{unit}-cp-e{n}", "conceptId": "es-c-hola", "correct": True} for n in range(1, 11)
    ])


def test_the_last_spanish_checkpoint_is_recorded_and_ends_what_is_written(client, auth_headers, mock_transport):
    sent = []
    mock_transport(_account(
        rpc={"replayed": False, "result": STORED}, sent=sent, done=[("spanish", a) for a in SPANISH_TRAIL],
    ))
    res = _put(client, auth_headers, _checkpoint(2))
    assert res.status_code == 200
    assert (sent[0]["p_kind"], sent[0]["p_first_try_correct"], sent[0]["p_main_total"]) == ("checkpoint", 10, 10)
    assert res.json()["summary"]["tracks"]["spanish"]["currentActivityId"] is None


def test_a_course_half_written_never_counts_its_checkpoints_as_the_whole_course(client, auth_headers, mock_transport):
    # finish_app_session gives "fundamentals_complete" when every checkpoint of p_kinds is passed, and never
    # when p_kinds has none. Spanish has 2 of its 6 units.
    sent = []
    mock_transport(_account(rpc={"replayed": False, "result": STORED}, sent=sent))
    _put(client, auth_headers, _checkpoint(2))
    _put(client, auth_headers, _spanish(activityId="review", kind="review"))
    _put(client, auth_headers, _lesson())
    assert [call["p_kinds"].count("checkpoint") for call in sent] == [0, 0, 6]


def test_a_resent_spanish_result_reports_replayed(client, auth_headers, mock_transport):
    mock_transport(_account(rpc={"replayed": True, "result": STORED}))
    assert _put(client, auth_headers, _spanish()).json()["replayed"] is True


def test_a_spanish_review_is_recorded_with_the_spanish_version(client, auth_headers, mock_transport):
    sent = []
    mock_transport(_account(rpc={"replayed": False, "result": STORED}, sent=sent, due=["c-hello", "es-c-hola"]))
    res = _put(client, auth_headers, _spanish(activityId="review", kind="review"))
    assert res.status_code == 200
    assert sent[0]["p_kind"] == "review"
    assert res.json()["summary"]["reviewsDue"] == 1


@pytest.mark.parametrize("version,activity", [("0.2.0", "es-fund-u1-l1"), ("es-1", "fund-u1-l1")])
def test_an_activity_of_another_course_is_refused(client, auth_headers, mock_transport, version, activity):
    sent = []
    mock_transport(_account(sent=sent))
    attempts = [{"exerciseId": e, "conceptId": "c-hello", "correct": True} for e in LESSON_1]
    res = _put(client, auth_headers, _lesson(contentVersion=version, activityId=activity, attempts=attempts))
    assert res.status_code == 422
    assert res.json()["detail"]["code"] == "invalid_activity"
    assert sent == []


def test_the_summary_of_each_course_has_its_trail_and_its_reviews(client, auth_headers, mock_transport):
    mock_transport(_account(
        due=["c-hello", "c-i-am", "es-c-hola"],
        done=[("fundamentals", "fund-u1-l1"), ("spanish", "es-fund-u1-l1")],
    ))
    spanish = client.get(f"{SUMMARY}?targetLanguage=es", headers=auth_headers).json()
    assert spanish["reviewsDue"] == 1
    assert spanish["tracks"]["spanish"] == {
        "completedActivityIds": ["es-fund-u1-l1"], "currentActivityId": "es-fund-u1-l2",
    }
    assert spanish["tracks"]["fundamentals"] == {
        "completedActivityIds": ["fund-u1-l1"], "currentActivityId": "fund-u1-l2",
    }
    assert spanish["xp"]["total"] == 120


@pytest.mark.parametrize("query", ["", "?targetLanguage=en", "?targetLanguage=pt"])
def test_an_app_that_does_not_study_spanish_never_sees_it(client, auth_headers, mock_transport, query):
    mock_transport(_account(due=["c-hello", "es-c-hola"], done=[("spanish", "es-fund-u1-l1")]))
    body = client.get(SUMMARY + query, headers=auth_headers).json()
    assert body["reviewsDue"] == 1
    assert sorted(body["tracks"]) == ["fundamentals", "travel"]
    due = client.get(DUE + query, headers=auth_headers).json()
    assert [concept["conceptId"] for concept in due] == ["c-hello"]


def test_the_spanish_student_reviews_only_spanish_concepts(client, auth_headers, mock_transport):
    mock_transport(_account(due=["c-hello", "es-c-hola"]))
    due = client.get(f"{DUE}?targetLanguage=es&limit=10", headers=auth_headers).json()
    assert [concept["conceptId"] for concept in due] == ["es-c-hola"]


def test_an_unknown_language_is_refused(client, auth_headers, mock_transport):
    mock_transport(_account())
    assert client.get(f"{SUMMARY}?targetLanguage=fr", headers=auth_headers).status_code == 422
    assert client.get(f"{DUE}?targetLanguage=fr", headers=auth_headers).status_code == 422


# ── The owner's switch (SPANISH_ENABLED) ──────────────────────────────────────


def _choose(client, auth_headers, language):
    return client.patch("/api/users/me/profile", json={"targetLanguage": language}, headers=auth_headers)


def test_spanish_cannot_be_chosen_while_it_is_off(client, auth_headers, mock_transport):
    written = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "PATCH":
            written.append(json.loads(request.content))
        return httpx.Response(200, json=[PROFILE])

    mock_transport(handler)
    res = _choose(client, auth_headers, "es")
    assert res.status_code == 409
    assert res.json()["detail"]["code"] == "course_unavailable"
    assert written == []
    assert _choose(client, auth_headers, "en").status_code == 200


def test_an_account_already_on_spanish_saves_its_profile_while_it_is_off(client, auth_headers, mock_transport):
    # The site sends the course with every save, and has let accounts choose Spanish before.
    written = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "PATCH":
            written.append(json.loads(request.content))
        return httpx.Response(200, json=[{**PROFILE, "target_language": "es"}])

    mock_transport(handler)
    res = client.patch("/api/users/me/profile", json={"fullName": "Bia", "targetLanguage": "es"}, headers=auth_headers)
    assert res.status_code == 200
    assert written[0]["full_name"] == "Bia"


def test_spanish_can_be_chosen_when_it_is_on(client, auth_headers, mock_transport, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setenv("SPANISH_ENABLED", "true")
    get_settings.cache_clear()
    mock_transport(lambda request: httpx.Response(200, json=[{**PROFILE, "target_language": "es"}]))
    res = _choose(client, auth_headers, "es")
    assert res.status_code == 200
    assert res.json()["targetLanguage"] == "es"


@pytest.mark.parametrize("ids,status", [
    (f"11111111-1111-1111-1111-111111111111, {USER.upper()}", 200),  # the account of the pilot
    ("11111111-1111-1111-1111-111111111111", 409),  # somebody else's
    (" , ", 409),
])
def test_the_pilot_opens_spanish_only_for_the_listed_accounts(client, auth_headers, mock_transport, monkeypatch, ids, status):
    from app.core.config import get_settings

    monkeypatch.setenv("SPANISH_USER_IDS", ids)
    get_settings.cache_clear()
    written = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "PATCH":
            written.append(json.loads(request.content)["target_language"])
        return httpx.Response(200, json=[PROFILE])

    mock_transport(handler)
    assert _choose(client, auth_headers, "es").status_code == status
    assert written == (["es"] if status == 200 else [])


def test_results_already_made_are_saved_while_spanish_is_off(client, auth_headers, mock_transport):
    mock_transport(_account(rpc={"replayed": False, "result": STORED}))
    assert _put(client, auth_headers, _spanish()).status_code == 200
