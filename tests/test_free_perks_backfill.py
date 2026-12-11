"""The one-off backfill of the free perks by person (flueai-app spec 2026-12-11-seguranca-voz-e-contas, A3): the
existing accounts' spending goes into free_perks_by_person, so a new account of the same mailbox finds it from the
deploy on. Supabase (Auth admin, the tables and merge_free_perks) is faked at the HTTP boundary."""
import asyncio
import hashlib
import hmac
import json

import httpx
import pytest

from app.services import free_perks, site_lessons

ANA_1, ANA_2, BIA, NO_MAIL = (f"00000000-0000-0000-0000-00000000000{n}" for n in range(1, 5))


def _key(mailbox: str) -> str:
    return hmac.new(b"perk-test-secret", mailbox.encode(), hashlib.sha256).hexdigest()


def _page(request: httpx.Request, rows: list, cap: int) -> httpx.Response:
    """PostgREST's answer: at most `cap` rows (its max-rows setting), from `offset`, `limit` of them when asked."""
    offset = int(request.url.params.get("offset", 0))
    limit = min(int(request.url.params.get("limit", cap)), cap)
    return httpx.Response(200, json=rows[offset:offset + limit])


def _supabase(merges: list, *, users_per_page=1000, rows_cap=1000, site_merges=None, lesson_rows=()):
    users = [
        {"id": ANA_1, "email": "ana@gmail.com"},
        {"id": ANA_2, "email": "A.na+2@googlemail.com"},
        {"id": BIA, "email": "bia@test.dev"},
        {"id": NO_MAIL, "email": None},  # a phone account: no person key, skipped
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        assert request.headers["apikey"] == "service-key"
        if path == "/auth/v1/admin/users":
            page, per_page = int(request.url.params["page"]), int(request.url.params["per_page"])
            assert per_page == users_per_page
            return httpx.Response(200, json={"users": users[(page - 1) * per_page: page * per_page]})
        if path.endswith("/plantao_free_minutes"):
            return _page(request, [
                {"user_id": ANA_1, "consumed_seconds": 70}, {"user_id": ANA_2, "consumed_seconds": 80},
                {"user_id": NO_MAIL, "consumed_seconds": 120},
            ], rows_cap)
        if path.endswith("/guided_lesson_trials"):
            assert request.url.params["order"].startswith("started_at.asc,lesson_id.asc")
            return _page(request, [
                {"user_id": ANA_2, "lesson_id": "l-a"}, {"user_id": BIA, "lesson_id": "l-b"},
                {"user_id": ANA_1, "lesson_id": "l-c"}, {"user_id": ANA_2, "lesson_id": "l-c"},
            ], rows_cap)
        if path.endswith("/lesson_time_usage"):
            assert request.url.params["lesson_id"] == "in.(" + ",".join(sorted(site_lessons.FREE_LESSON_IDS)) + ")"
            return _page(request, list(lesson_rows), rows_cap)
        if path.endswith("/rpc/merge_free_site_lessons"):
            (site_merges if site_merges is not None else []).append(json.loads(request.content))
            return httpx.Response(200, json=1)
        if path.endswith("/rpc/merge_free_perks"):
            merges.append(json.loads(request.content))
            return httpx.Response(200, json=json.loads(request.content)["p_plantao_seconds"])
        raise AssertionError(f"unexpected call {path}")

    return handler


def test_the_backfill_merges_each_person_s_accounts(mock_transport):
    merges = []
    mock_transport(_supabase(merges))
    counts = asyncio.run(free_perks.backfill())
    # Ana's two accounts are one person: 70 + 80 s spent, and the lessons in the order they were taken, once.
    assert sorted(merges, key=lambda m: m["p_identity"]) == sorted([
        {"p_identity": _key("ana@gmail.com"), "p_plantao_seconds": 150, "p_trial_lesson_ids": ["l-a", "l-c"]},
        {"p_identity": _key("bia@test.dev"), "p_plantao_seconds": 0, "p_trial_lesson_ids": ["l-b"]},
    ], key=lambda m: m["p_identity"])
    assert counts == {"accounts": 4, "people": 2, "skipped": 1}


def test_the_backfill_reads_every_page_of_accounts(mock_transport, monkeypatch):
    monkeypatch.setattr(free_perks, "USERS_PER_PAGE", 3)
    merges = []
    mock_transport(_supabase(merges, users_per_page=3))
    assert asyncio.run(free_perks.backfill())["accounts"] == 4
    assert len(merges) == 2


def test_without_the_secret_the_backfill_writes_nothing(mock_transport, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setenv("PERK_IDENTITY_SECRET", "")
    get_settings.cache_clear()
    merges = []
    mock_transport(_supabase(merges))
    with pytest.raises(free_perks.NoPersonKey):
        asyncio.run(free_perks.backfill())
    assert merges == []


def test_the_backfill_reads_every_page_of_the_tables(mock_transport, monkeypatch):
    # Review suggestion (11/12/2026): PostgREST answers at most a page of rows; the backfill must read them all.
    monkeypatch.setattr(free_perks, "ROWS_PER_PAGE", 2, raising=False)
    merges = []
    mock_transport(_supabase(merges, rows_cap=2))
    asyncio.run(free_perks.backfill())
    assert sorted(merges, key=lambda m: m["p_identity"]) == sorted([
        {"p_identity": _key("ana@gmail.com"), "p_plantao_seconds": 150, "p_trial_lesson_ids": ["l-a", "l-c"]},
        {"p_identity": _key("bia@test.dev"), "p_plantao_seconds": 0, "p_trial_lesson_ids": ["l-b"]},
    ], key=lambda m: m["p_identity"])


def test_the_backfill_keeps_an_exempt_account_as_its_own_person(mock_transport, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setenv("PERK_EXEMPT_USER_IDS", ANA_2)
    get_settings.cache_clear()
    merges = []
    mock_transport(_supabase(merges))
    asyncio.run(free_perks.backfill())
    account_key = hmac.new(b"perk-test-secret", f"account:{ANA_2}".encode(), hashlib.sha256).hexdigest()
    assert sorted(merges, key=lambda m: m["p_identity"]) == sorted([
        {"p_identity": _key("ana@gmail.com"), "p_plantao_seconds": 70, "p_trial_lesson_ids": ["l-c"]},
        {"p_identity": account_key, "p_plantao_seconds": 80, "p_trial_lesson_ids": ["l-a", "l-c"]},
        {"p_identity": _key("bia@test.dev"), "p_plantao_seconds": 0, "p_trial_lesson_ids": ["l-b"]},
    ], key=lambda m: m["p_identity"])


def test_the_backfill_keeps_the_site_s_free_lessons_by_person(mock_transport, monkeypatch):
    # Owner's decision E4 (11/12/2026): the site's free lessons an account already used (its lesson time rows) count
    # for its person, so a new account of the same e-mail does not get them again. Read page by page too.
    monkeypatch.setattr(free_perks, "ROWS_PER_PAGE", 2, raising=False)
    merges, site_merges = [], []
    rows = [
        {"user_id": ANA_1, "lesson_id": "beginner-01-verb-to-be"},
        {"user_id": BIA, "lesson_id": "es-beginner-01-ser-estar"},
        {"user_id": ANA_2, "lesson_id": "beginner-01-verb-to-be"},
        {"user_id": ANA_2, "lesson_id": "beginner-02-personal-pronouns"},
        {"user_id": NO_MAIL, "lesson_id": "beginner-03-simple-present"},
    ]
    mock_transport(_supabase(merges, rows_cap=2, site_merges=site_merges, lesson_rows=rows))
    asyncio.run(free_perks.backfill())
    assert sorted(site_merges, key=lambda m: m["p_identity"]) == sorted([
        {"p_identity": _key("ana@gmail.com"), "p_lesson_ids": ["beginner-01-verb-to-be", "beginner-02-personal-pronouns"]},
        {"p_identity": _key("bia@test.dev"), "p_lesson_ids": ["es-beginner-01-ser-estar"]},
    ], key=lambda m: m["p_identity"])
