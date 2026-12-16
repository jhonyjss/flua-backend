"""Minimal Supabase REST client using the service-role key (bypasses RLS).

Used for server-side table access (stripe_customers, subscriptions) — parity
with `serverSupabaseServiceRole` in the Nuxt server.
"""
import logging

import httpx
from fastapi import HTTPException

from app.core.config import get_settings
from app.core.http import http_client

logger = logging.getLogger(__name__)


def _headers(settings, *, upsert: bool = False, ignore_duplicates: bool = False) -> dict:
    headers = {
        "apikey": settings.supabase_service_key,
        "Authorization": f"Bearer {settings.supabase_service_key}",
        "Content-Type": "application/json",
        "Prefer": "return=representation",
    }
    if upsert:
        resolution = "ignore-duplicates" if ignore_duplicates else "merge-duplicates"
        headers["Prefer"] = f"resolution={resolution},return=representation"
    return headers


def _require_config(settings) -> None:
    if not settings.supabase_url or not settings.supabase_service_key:
        raise HTTPException(500, "Supabase service credentials not configured")


async def select_one(table: str, filters: dict[str, str]) -> dict | None:
    """SELECT * FROM table WHERE ... LIMIT 1."""
    settings = get_settings()
    _require_config(settings)
    params = {f"{k}": f"eq.{v}" for k, v in filters.items()}
    params["limit"] = "1"
    async with http_client(timeout=15.0) as client:
        res = await client.get(
            f"{settings.supabase_url}/rest/v1/{table}",
            params=params,
            headers=_headers(settings),
        )
    if res.status_code != 200:
        raise HTTPException(502, f"Supabase error {res.status_code}: {res.text[:200]}")
    rows = res.json()
    return rows[0] if rows else None


async def select_many(
    table: str,
    filters: dict[str, str],
    *,
    select: str = "*",
    order: str | None = None,
    limit: int | None = None,
    in_filters: dict[str, list[str]] | None = None,
    op_filters: dict[str, str] | None = None,
    offset: int | None = None,
) -> list[dict]:
    """SELECT <select> FROM table WHERE ... [IN (...)] [ORDER BY] [LIMIT] [OFFSET].

    `op_filters` takes PostgREST operators as they are, e.g. {"due_day": "lte.2026-10-14"}."""
    settings = get_settings()
    _require_config(settings)
    params: dict[str, str] = {k: f"eq.{v}" for k, v in filters.items()}
    for col, values in (in_filters or {}).items():
        params[col] = f"in.({','.join(values)})"
    params.update(op_filters or {})
    params["select"] = select
    if order:
        params["order"] = order
    if limit:
        params["limit"] = str(limit)
    if offset:
        params["offset"] = str(offset)
    async with http_client(timeout=15.0) as client:
        res = await client.get(
            f"{settings.supabase_url}/rest/v1/{table}",
            params=params,
            headers=_headers(settings),
        )
    if res.status_code != 200:
        raise HTTPException(502, f"Supabase error {res.status_code}: {res.text[:200]}")
    return res.json()


async def insert(table: str, row: dict) -> dict | None:
    """INSERT one row; returns the created row."""
    settings = get_settings()
    _require_config(settings)
    async with http_client(timeout=15.0) as client:
        res = await client.post(
            f"{settings.supabase_url}/rest/v1/{table}",
            json=row,
            headers=_headers(settings),
        )
    if res.status_code not in (200, 201):
        raise HTTPException(502, f"Supabase insert error {res.status_code}: {res.text[:200]}")
    rows = res.json()
    return rows[0] if isinstance(rows, list) and rows else None


async def update(table: str, filters: dict[str, str], values: dict) -> None:
    """UPDATE table SET values WHERE ..."""
    settings = get_settings()
    _require_config(settings)
    params = {k: f"eq.{v}" for k, v in filters.items()}
    async with http_client(timeout=15.0) as client:
        res = await client.patch(
            f"{settings.supabase_url}/rest/v1/{table}",
            params=params,
            json=values,
            headers=_headers(settings),
        )
    if res.status_code not in (200, 204):
        raise HTTPException(502, f"Supabase update error {res.status_code}: {res.text[:200]}")


async def update_returning(
    table: str, filters: dict[str, str], values: dict, *, op_filters: dict[str, str] | None = None,
) -> list[dict]:
    """UPDATE ... WHERE ... RETURNING *. `op_filters` takes PostgREST operators as they are
    (e.g. {"completed_at": "is.null"}), so a conditional update can claim a row exactly once."""
    settings = get_settings()
    _require_config(settings)
    params = {k: f"eq.{v}" for k, v in filters.items()}
    params.update(op_filters or {})
    async with http_client(timeout=15.0) as client:
        res = await client.patch(
            f"{settings.supabase_url}/rest/v1/{table}",
            params=params,
            json=values,
            headers=_headers(settings),
        )
    if res.status_code not in (200, 204):
        raise HTTPException(502, f"Supabase update error {res.status_code}: {res.text[:200]}")
    rows = res.json() if res.status_code == 200 and res.content else []
    return rows if isinstance(rows, list) else []


async def upsert(table: str, row: dict | list[dict], on_conflict: str, *, ignore_duplicates: bool = False) -> list[dict]:
    """Return the rows PostgREST wrote. With ignore_duplicates, a skipped conflict returns no row."""
    settings = get_settings()
    _require_config(settings)
    async with http_client(timeout=15.0) as client:
        res = await client.post(
            f"{settings.supabase_url}/rest/v1/{table}?on_conflict={on_conflict}",
            json=row,
            headers=_headers(settings, upsert=True, ignore_duplicates=ignore_duplicates),
        )
    if res.status_code not in (200, 201):
        raise HTTPException(502, f"Supabase upsert error {res.status_code}: {res.text[:200]}")
    try:
        written = res.json() if res.content else []
    except ValueError:
        return []  # No confirmation. Do not turn a successful write into a retry.
    return written if isinstance(written, list) else []


async def delete_storage_prefix(bucket: str, prefix: str) -> int:
    """Removes every object under `prefix` in `bucket`; returns how many were removed."""
    settings = get_settings()
    _require_config(settings)
    async with http_client(timeout=20.0) as client:
        listed = await client.post(
            f"{settings.supabase_url}/storage/v1/object/list/{bucket}",
            json={"prefix": prefix, "limit": 1000},
            headers=_headers(settings),
        )
        if listed.status_code != 200:
            raise HTTPException(502, f"Supabase storage list error {listed.status_code}: {listed.text[:200]}")
        names = [f"{prefix.rstrip('/')}/{item['name']}" for item in listed.json() if item.get("name")]
        if not names:
            return 0
        removed = await client.request(
            "DELETE",
            f"{settings.supabase_url}/storage/v1/object/{bucket}",
            json={"prefixes": names},
            headers=_headers(settings),
        )
    if removed.status_code not in (200, 204):
        raise HTTPException(502, f"Supabase storage delete error {removed.status_code}: {removed.text[:200]}")
    return len(names)


async def delete_auth_user(user_id: str) -> None:
    """Deletes the Supabase Auth user; profiles and every user table cascade from it.

    A user that is already gone is a deleted user: the call can be repeated."""
    settings = get_settings()
    _require_config(settings)
    async with http_client(timeout=15.0) as client:
        res = await client.delete(
            f"{settings.supabase_url}/auth/v1/admin/users/{user_id}",
            headers=_headers(settings),
        )
    if res.status_code in (200, 204):
        return
    if _says_user_not_found(res):
        logger.info("auth user %s was already deleted", user_id)
        return
    raise HTTPException(502, f"Supabase auth delete error {res.status_code}: {res.text[:200]}")


def _says_user_not_found(res: httpx.Response) -> bool:
    """True when Supabase Auth answers that it has no such user: an earlier request deleted the login.

    Only its own `user_not_found` counts. Any other 404 (the API gateway, a path that does not exist,
    an id that is not a UUID) stays a failure, or the route would report deletions that never
    happened. The code comes in `error_code`, or in `code` for a request that sends
    X-Supabase-Api-Version (supabase/auth, internal/api/errors.go).
    """
    if res.status_code != 404:
        return False
    try:
        body = res.json()
    except ValueError:
        return False
    return isinstance(body, dict) and "user_not_found" in (body.get("error_code"), body.get("code"))


async def rpc(fn: str, params: dict) -> list[dict] | dict:
    """Call a Postgres function via PostgREST RPC (e.g. vector search)."""
    settings = get_settings()
    _require_config(settings)
    async with http_client(timeout=20.0) as client:
        res = await client.post(
            f"{settings.supabase_url}/rest/v1/rpc/{fn}",
            json=params,
            headers=_headers(settings),
        )
    if res.status_code not in (200, 201):
        raise HTTPException(502, f"Supabase rpc error {res.status_code}: {res.text[:200]}")
    return res.json()
