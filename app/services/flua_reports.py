"""Reports of a Flua reply (flua_reports). The table lives in the flueai repo's migrations
(20261212_plantao_fallback_and_reports.sql): RLS on and no policy, so only this service-role client reads and writes
it; the owner reads it by SQL. Rows cascade from auth.users on account deletion."""
import logging
from datetime import timedelta

import httpx
from fastapi import HTTPException

from app.core import clock
from app.schemas.reports import FluaReportRequest
from app.services import supabase_admin as db

logger = logging.getLogger(__name__)

TABLE = "flua_reports"
# Per account, over the last hour, counted in the table: the API runs on more than one machine, so a limit kept in
# memory would let each machine take its own ten.
HOURLY_LIMIT = 10
WINDOW = timedelta(hours=1)


class ReportLimitReached(Exception):
    """The account sent HOURLY_LIMIT reports in the last hour."""


class ReportUnavailable(Exception):
    """The table could not be read or written; nothing was kept."""


def _why(err: Exception) -> str:
    """Supabase's status, or the network error's name: never its body, which may echo the report."""
    return str(err.status_code) if isinstance(err, HTTPException) else type(err).__name__


async def save(user_id: str, body: FluaReportRequest) -> str:
    """Keeps the report and returns its id. Two reports sent at the same moment may both pass a count of nine:
    the limit is there to stop a loop, not to be exact."""
    since = (clock.now() - WINDOW).isoformat()
    try:
        recent = await db.select_many(
            TABLE, {"user_id": user_id}, select="id", op_filters={"created_at": f"gte.{since}"}, limit=HOURLY_LIMIT,
        )
    except (HTTPException, httpx.HTTPError) as err:  # Supabase refused, or was out of reach
        logger.warning("flua_report not saved: count unreadable (%s)", _why(err))
        raise ReportUnavailable from err
    if len(recent) >= HOURLY_LIMIT:
        logger.info("flua_report_limit user=%s", user_id)
        raise ReportLimitReached
    row = {
        "user_id": user_id,
        "screen": body.screen,
        "session_id": str(body.sessionId) if body.sessionId else None,
        "detail": body.detail,
        "flua_lines": body.fluaLines,
        "reason": body.reason,
        "note": body.note,
    }
    try:
        saved = await db.insert(TABLE, row)
    except (HTTPException, httpx.HTTPError) as err:
        logger.warning("flua_report not saved: insert failed (%s)", _why(err))
        raise ReportUnavailable from err
    if not saved or not saved.get("id"):
        logger.warning("flua_report not saved: insert returned no row")
        raise ReportUnavailable
    # The reason and the screen only: never the lines, the topic or the note.
    logger.info("flua_report_saved id=%s screen=%s reason=%s", saved["id"], body.screen, body.reason)
    return saved["id"]
