"""The Plantão tables on a real Postgres (flueai migration 20261208_plantao.sql): deleting the account takes
its Resumos do Plantão and its Minutos grátis do Plantão, the client roles see nothing, and the free seconds
add up. Run against a dedicated *_test database:

    PLANTAO_TEST_DSN=postgresql://postgres@127.0.0.1:5432/plantao_test \
    PLANTAO_MIGRATION_PATH=../flueai/supabase/migrations/20261208_plantao.sql pytest tests/test_plantao_postgres.py

psql must be on PATH (or PSQL=/path/to/psql)."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

DSN = os.environ.get("PLANTAO_TEST_DSN")
MIGRATION = os.environ.get("PLANTAO_MIGRATION_PATH")
PSQL = os.environ.get("PSQL") or shutil.which("psql")
pytestmark = pytest.mark.skipif(
    not DSN or not MIGRATION or not PSQL, reason="Dedicated Postgres, migration path and psql required"
)

ANA = "00000000-0000-0000-0000-00000000000a"
BIA = "00000000-0000-0000-0000-00000000000b"
SUMMARY = '{"topics": ["Viagem"], "reached": "x", "nextTopics": [], "recurringErrors": []}'


def sql(statement: str, *, role: str | None = None) -> str:
    """Runs SQL as the owner (or as `role`, inside one transaction) and returns the rows, one per line."""
    script = f"begin; set local role {role}; {statement}; commit;" if role else statement
    done = subprocess.run(
        [PSQL, DSN, "-v", "ON_ERROR_STOP=1", "-X", "-q", "-At", "-c", script],
        capture_output=True, text=True, check=False,
    )
    if done.returncode != 0:
        raise RuntimeError(done.stderr.strip())
    return done.stdout.strip()


@pytest.fixture(autouse=True)
def schema():
    assert DSN.rsplit("/", 1)[-1].split("?")[0].endswith("_test"), "Must use an isolated test database"
    sql(
        "drop table if exists public.plantao_summaries, public.plantao_free_minutes, public.voice_session_metrics;"
        "drop function if exists public.add_plantao_free_seconds(uuid, integer);"
        "create schema if not exists auth;"
        "drop table if exists auth.users cascade;"
        "create table auth.users(id uuid primary key);"
        "do $$ begin"
        "  if not exists (select 1 from pg_roles where rolname='anon') then create role anon; end if;"
        "  if not exists (select 1 from pg_roles where rolname='authenticated') then create role authenticated; end if;"
        "  if not exists (select 1 from pg_roles where rolname='service_role') then create role service_role; end if;"
        "end $$;"
        # The table as it is before the migration, with the CHECK the migration widens.
        "create table public.voice_session_metrics(id serial primary key, mode text not null,"
        "  constraint voice_session_metrics_mode_check check (mode in ('lesson','free_practice','guided_lesson')));"
    )
    # What Supabase grants the client roles on every table created in public (default privileges, at CREATE).
    sql("grant usage on schema public to anon, authenticated, service_role;"
        "alter default privileges in schema public grant all on tables to anon, authenticated, service_role;")
    sql(Path(MIGRATION).read_text())
    sql(f"insert into auth.users values ('{ANA}'), ('{BIA}')")


def _summary(user: str, session: str) -> str:
    return (f"insert into public.plantao_summaries (user_id, session_id, topic, language, level, summary) "
            f"values ('{user}', '{session}', 'Viagem', 'en', 'basic', '{SUMMARY}')")


def test_deleting_the_account_takes_its_summaries_and_free_minutes():
    sql(_summary(ANA, "00000000-0000-0000-0000-000000000001"))
    sql(_summary(ANA, "00000000-0000-0000-0000-000000000002"))
    sql(_summary(BIA, "00000000-0000-0000-0000-000000000003"))
    sql(f"select public.add_plantao_free_seconds('{ANA}', 45)")
    sql(f"select public.add_plantao_free_seconds('{BIA}', 30)")

    sql(f"delete from auth.users where id = '{ANA}'")

    assert sql("select user_id from public.plantao_summaries") == BIA
    assert sql("select user_id || ' ' || consumed_seconds from public.plantao_free_minutes") == f"{BIA} 30"


def test_optional_question_coexists_with_a_legacy_summary_without_a_migration():
    sql(_summary(ANA, "00000000-0000-0000-0000-000000000001"))
    sql(_summary(BIA, "00000000-0000-0000-0000-000000000002"))
    sql("update public.plantao_summaries set summary = summary || "
        f"jsonb_build_object('pendingQuestion', 'Parte favorita do trabalho') where user_id = '{ANA}'")
    assert sql(f"select summary->>'pendingQuestion' from public.plantao_summaries where user_id = '{ANA}'") == (
        "Parte favorita do trabalho"
    )
    assert sql(f"select summary ? 'pendingQuestion' from public.plantao_summaries where user_id = '{BIA}'") == "f"


def test_one_summary_per_session_of_an_account():
    session = "00000000-0000-0000-0000-000000000001"
    sql(_summary(ANA, session))
    with pytest.raises(RuntimeError, match="duplicate key"):
        sql(_summary(ANA, session))
    sql(_summary(BIA, session))
    assert sql("select count(*) from public.plantao_summaries") == "2"


def test_the_free_seconds_add_up_and_never_go_down():
    assert sql(f"select public.add_plantao_free_seconds('{ANA}', 45)") == "45"
    assert sql(f"select public.add_plantao_free_seconds('{ANA}', 30)") == "75"
    assert sql(f"select public.add_plantao_free_seconds('{ANA}', -50)") == "75"
    assert sql(f"select consumed_seconds from public.plantao_free_minutes where user_id = '{ANA}'") == "75"


def test_the_client_roles_see_nothing_and_cannot_spend():
    sql(_summary(ANA, "00000000-0000-0000-0000-000000000001"))
    sql(f"select public.add_plantao_free_seconds('{ANA}', 45)")
    # Since the review of 2026-12-09 the migration revokes the default grants too: a read is refused outright,
    # not just filtered to zero rows by RLS.
    for role in ("anon", "authenticated"):
        for table in ("plantao_summaries", "plantao_free_minutes"):
            with pytest.raises(RuntimeError, match="permission denied"):
                sql(f"select count(*) from public.{table}", role=role)
        with pytest.raises(RuntimeError, match="permission denied"):
            sql(f"select public.add_plantao_free_seconds('{ANA}', 1)", role=role)


def test_the_client_roles_hold_no_grant_on_the_tables():
    for role in ("anon", "authenticated"):
        for table in ("plantao_summaries", "plantao_free_minutes"):
            assert sql(f"select has_table_privilege('{role}', 'public.{table}', 'SELECT,INSERT,UPDATE,DELETE')") == "f"
    assert sql("select has_table_privilege('service_role', 'public.plantao_summaries', 'SELECT,INSERT')") == "t"


def test_the_metrics_accept_the_plantao_mode():
    sql("insert into public.voice_session_metrics (mode) values ('plantao')")
    with pytest.raises(RuntimeError, match="voice_session_metrics_mode_check"):
        sql("insert into public.voice_session_metrics (mode) values ('chat')")
