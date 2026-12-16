"""FastAPI ↔ PostgREST boundary. Transaction rules run against PostgreSQL in
flueai/supabase/tests/communication_battles.test.sql.
"""
import json

import httpx
import pytest

from app.services import battles

ROOT = "/api/battles"
USER = "00000000-0000-0000-0000-000000000001"
GAME = "f9c4c82a-ddaa-49b3-a174-282a007e0176"
INVITE = "0123456789abcdef" * 2
QUESTION = {
    "round": 1, "category": "grammar", "prompt": "Complete", "sentence": "___ apple.",
    "options": ["A", "An", "It"],
}
WAITING = {
    "id": GAME, "status": "waiting", "level": "A1", "expires_at": "2026-12-31T16:00:00Z",
    "invite": INVITE, "answered": 0, "question": QUESTION, "revealed": [], "points_earned": None,
}


def install(mock_transport, value, status=200):
    calls = []

    def handler(request):
        assert request.method == "POST"
        assert request.url.path == "/rest/v1/rpc/communication_battle"
        assert request.headers["authorization"] == "Bearer service-key"
        calls.append(json.loads(request.content))
        return httpx.Response(status, json=value(calls[-1]) if callable(value) else value)

    mock_transport(handler)
    return calls


@pytest.mark.parametrize(("method", "path"), [
    ("GET", ""), ("GET", "/ranking"), ("GET", f"/{GAME}"),
    ("POST", "/find"), ("POST", "/join"), ("POST", f"/{GAME}/answer"),
])
def test_needs_account(client, method, path):
    assert client.request(method, ROOT + path).status_code == 401


@pytest.mark.parametrize("level", ["A1", "A2", "B1", "B2", "C1", "C2"])
def test_find_draws_private_decks_and_filters_response(client, auth_headers, mock_transport, level):
    row = {**WAITING, "host": USER, "deck": [], "guest_picks": [1], "question": {
        **QUESTION, "correct": 1, "explanation": "secret",
    }}
    def reply(call):
        return {"level": level, "used": []} if call["p_action"] == "history" else row

    calls = install(mock_transport, reply)
    response = client.post(ROOT + "/find", headers=auth_headers, json={"user_id": GAME, "level": "B2"})
    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"]
    assert response.json() == WAITING
    history, call = calls
    assert history == {"p_action": "history", "p_user_id": USER, "p_payload": {}}
    assert call["p_user_id"] == USER
    assert call["p_action"] == "find"
    decks = call["p_payload"]["decks"]
    assert set(decks) == {level}
    deck = decks[level]
    assert len({battles._sentence_key(q["sentence"]) for q in deck}) == 6
    for category, originals in battles._questions(level).items():
        questions = [q for q in deck if q["category"] == category]
        assert len(questions) == 3
        for question in questions:
            original = originals[battles._sentence_key(question["sentence"])]
            assert len(set(question["options"])) == 3
            assert question["options"][question["correct"]] == original["options"][original["correct"]]


def test_key_matches_postgres_and_ignores_typography():
    key = battles._sentence_key("ＨeLLo__  WORLD !")
    assert key == "b94d27b9934d3e08a52e52d7da7dabfac484efe37a5380ee9088f7ace2efcde9"
    assert battles._sentence_key("I’d ___ like a coffee!") == battles._sentence_key("i'd like a coffee.")


def test_server_uses_lifetime_history_and_exhaustion_still_allows_resume(client, auth_headers, mock_transport):
    pools = battles._questions("A1")
    keys = set(pools["grammar"]) | set(pools["vocabulary"])
    allowed = {battles._sentence_key(q["sentence"]) for q in battles._draw(pools, set())}
    history = {"level": "A1", "used": sorted(keys - allowed)}

    def reply(call):
        return history if call["p_action"] == "history" else WAITING

    calls = install(mock_transport, reply)
    assert client.post(ROOT + "/find", headers=auth_headers, json={"used": []}).json() == WAITING
    proposal = calls[-1]["p_payload"]["decks"]["A1"]
    assert {battles._sentence_key(q["sentence"]) for q in proposal} == allowed
    history["used"] = sorted(keys)
    assert client.post(ROOT + "/find", headers=auth_headers).json() == WAITING
    assert calls[-1]["p_payload"]["decks"] == {}


@pytest.mark.parametrize("level", ["A1", "A2", "B1", "B2", "C1", "C2"])
def test_catalog_plays_full_decks_to_exhaustion_without_recycling(level):
    pools = battles._questions(level)
    capacity = min(len(pool) for pool in pools.values()) // 3
    assert capacity >= 101
    used = set()
    for _ in range(capacity):
        deck = battles._draw(pools, used)
        assert deck is not None
        assert len(deck) == 6
        assert sum(q["category"] == "grammar" for q in deck) == 3
        keys = {battles._sentence_key(q["sentence"]) for q in deck}
        assert len(keys) == 6 and used.isdisjoint(keys)
        used.update(keys)
    assert battles._draw(pools, used) is None


def test_sampler_preserves_diversity_and_never_recycles():
    pools = {"grammar": {}, "vocabulary": {}}
    for category, pool in pools.items():
        for n in range(12):
            topic = str(n % 3)
            pool[f"{category}{n}"] = {
                "sentence": f"{category}{n}", "category": category, "correct": 0,
                "options": [topic, "other", "more"], "explanation": topic,
            }

    used = set()
    for _ in range(4):
        deck = battles._draw(pools, used)
        assert {q["explanation"] for q in deck if q["category"] == "grammar"} == {"0", "1", "2"}
        assert {q["options"][q["correct"]] for q in deck if q["category"] == "vocabulary"} == {"0", "1", "2"}
        assert used.isdisjoint(q["sentence"] for q in deck)
        used.update(q["sentence"] for q in deck)
    assert len(used) == 24
    assert battles._draw(pools, used) is None


def test_sampler_handles_overlap_and_one_category_running_out():
    row = {"correct": 0, "options": ["yes", "no", "later"], "explanation": "Same rule"}
    pools = {kind: {n: {**row, "category": kind, "sentence": n} for n in letters}
             for kind, letters in (("grammar", "abcdef"), ("vocabulary", "def"))}
    deck = battles._draw(pools, set())
    assert {q["sentence"] for q in deck} == set("abcdef")
    assert battles._draw(pools, {"f"}) is None
    assert battles._draw(pools, {"a"}) is None


def test_join_get_and_answer_payloads(client, auth_headers, mock_transport):
    paired = {**WAITING, "invite": None, "status": "paired"}
    calls = install(mock_transport, paired)
    response = client.post(ROOT + "/join", headers=auth_headers, json={"invite": INVITE})
    assert response.json() == paired
    assert client.get(f"{ROOT}/{GAME}", headers=auth_headers).json() == paired
    assert [c["p_payload"] for c in calls] == [{"invite": INVITE}, {"id": GAME}]
    assert all(c["p_user_id"] == USER for c in calls)
    partial = {
        **paired, "answered": 1, "question": {**QUESTION, "round": 2},
        "revealed": [{**QUESTION, "mine": 0, "theirs": 2, "correct": 1, "explanation": "An apple."}],
    }
    calls = install(mock_transport, partial)
    response = client.post(f"{ROOT}/{GAME}/answer", headers=auth_headers, json={"round": 1, "choice": 0})
    assert response.json() == partial
    assert calls == [{"p_action": "answer", "p_payload": {"id": GAME, "round": 1, "choice": 0}, "p_user_id": USER}]


@pytest.mark.parametrize("body", [
    {"round": 0, "choice": 0}, {"round": 7, "choice": 0}, {"round": 1, "choice": 3},
    {"round": 1, "choice": True}, {"round": "1", "choice": 2},
    {"round": 1, "choice": 0, "points": 20}, {"round": 2, "choice": 1, "user_id": GAME},
])
def test_refuses_invalid_answers(client, auth_headers, mock_transport, body):
    calls = install(mock_transport, None)
    assert client.post(f"{ROOT}/{GAME}/answer", headers=auth_headers, json=body).status_code == 422
    assert calls == []


def test_refuses_invalid_invite_and_rate_limits(client, auth_headers, mock_transport):
    calls = install(mock_transport, {"error": "battle_unavailable"})
    assert client.post(ROOT + "/join", headers=auth_headers, json={"invite": "wrong"}).status_code == 422
    assert calls == []
    for _ in range(11):
        assert client.post(ROOT + "/join", headers=auth_headers, json={"invite": INVITE}).status_code == 404
    assert client.post(ROOT + "/join", headers=auth_headers, json={"invite": INVITE}).status_code == 429


def test_ranking_and_summary_are_for_current_user(client, auth_headers, mock_transport):
    season = {"level": "A2", "season": "2026-12"}
    summary = {**season, "points": 0, "remaining": 3, "position": None, "battle": None}
    calls = install(mock_transport, summary)
    assert client.get(ROOT, headers=auth_headers).json() == summary
    assert calls[0]["p_action"] == "summary"
    entry = {"position": 1, "alias": "Aluno A", "points": 20, "me": False}
    calls = install(mock_transport, {**season, "entries": [{**entry, "user_id": GAME}]})
    assert client.get(ROOT + "/ranking", headers=auth_headers).json() == {**season, "entries": [entry]}
    assert calls[0] == {"p_action": "ranking", "p_user_id": USER, "p_payload": {}}


@pytest.mark.parametrize(("code", "status"), [
    ("battle_expired", 410), ("battle_unavailable", 404), ("level_mismatch", 409),
    ("daily_limit", 409), ("battle_repeat", 409), ("battle_exhausted", 409), ("battle_active", 409), ("level_required", 403), ("battle_forbidden", 403),
])
def test_maps_only_known_error_codes(client, auth_headers, mock_transport, code, status):
    install(mock_transport, {"error": code})
    response = client.post(ROOT + "/join", headers=auth_headers, json={"invite": INVITE})
    assert response.status_code == status
    assert response.json() == {"detail": {"code": code}}


@pytest.mark.parametrize(("db_status", "expected"), [(400, 503), (200, 502)])
def test_does_not_leak_database_errors(client, auth_headers, mock_transport, db_status, expected):
    install(mock_transport, {"message": "private content", "error": INVITE}, db_status)
    response = client.get(ROOT, headers=auth_headers)
    assert response.status_code == expected
    assert response.json() == {"detail": {"code": "battle_service_unavailable"}}
