"""The panel's record of actions (`panel_actions`, migration 20261222000200 in the site repo).

The site writes the other actions (server/utils/panelActions.ts there); this backend writes the ones it carries out.
The line holds ids only, so it does not keep the e-mail or the name of a deleted student.
"""
import logging
from collections.abc import Coroutine
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException

from app.services import supabase_admin as db

logger = logging.getLogger(__name__)


async def record(actor_id: str, action: str, student_id: str, act: Coroutine[Any, Any, None]) -> None:
    """Runs `act` with a line on record from before it starts. No line, no action."""
    try:
        line = await db.insert("panel_actions", {"actor_id": actor_id, "action": action, "student_id": student_id})
        line_id = line["id"]
    except Exception as err:
        act.close()
        logger.error("panel action %s on %s refused: no line on record: %s", action, student_id, getattr(err, "detail", err))
        raise HTTPException(503, {
            "code": "record_unavailable", "message": "O registro de ações não respondeu. Nada foi feito."}) from err
    try:
        await act
    except BaseException:
        await _close(line_id, "failed")
        raise
    await _close(line_id, "done")


async def _close(line_id: str, status: str) -> None:
    """The action has already happened, or not: a result that cannot be written leaves the line as `started`."""
    try:
        await db.update("panel_actions", {"id": line_id},
                        {"status": status, "finished_at": datetime.now(timezone.utc).isoformat()})
    except Exception as err:  # noqa: BLE001
        logger.error("panel action %s: result %s not recorded: %s", line_id, status, getattr(err, "detail", err))
