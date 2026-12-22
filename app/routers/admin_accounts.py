"""What the owner does to a student's account from the panel on flueai.io (flueai-app spec 2026-12-22-painel-do-dono)."""
import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from app.core.auth import AuthUser, get_current_user
from app.services import account, panel_actions
from app.services import supabase_admin as db

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/admin/users", tags=["admin"])


async def _role(user_id: str) -> str | None:
    """The account's role, from the database and not from the token. None: there is no such account."""
    try:
        row = await db.select_one("profiles", {"id": user_id})
    except Exception as err:
        logger.warning("role of %s unreadable: %s", user_id, getattr(err, "detail", err))
        raise HTTPException(503, {
            "code": "accounts_unavailable", "message": "Não conseguimos ler a conta agora. Nada foi feito."}) from err
    return (row or {}).get("role") if row else None


async def require_admin(user: AuthUser = Depends(get_current_user)) -> AuthUser:
    if await _role(user.id) != "admin":
        raise HTTPException(403, "Só administradores")
    return user


async def _delete(user_id: str) -> None:
    try:
        await account.delete_account(user_id)
    except HTTPException as err:
        if isinstance(err.detail, dict):  # `billing_unavailable`: nothing was touched
            raise
        logger.error("account deletion by the panel stopped for %s: %s", user_id, err.detail)
        raise _unfinished() from err
    except Exception as err:
        logger.exception("account deletion by the panel stopped for %s", user_id)
        raise _unfinished() from err


def _unfinished() -> HTTPException:
    return HTTPException(502, {
        "code": "deletion_unfinished", "message": "A exclusão não terminou. Tente de novo: ela continua de onde parou."})


@router.delete("/{user_id}", status_code=204)
async def delete_student(user_id: UUID, admin: AuthUser = Depends(require_admin)) -> None:
    """Deletes the account exactly as DELETE /api/users/me does: Stripe stops first, or the account stays."""
    target = str(user_id)
    if target == admin.id:
        raise HTTPException(403, {"code": "own_account", "message": "Você não pode excluir a própria conta pelo painel."})
    role = await _role(target)
    if role is None:
        raise HTTPException(404, {"code": "not_found", "message": "Esta conta não existe mais."})
    if role == "admin":
        raise HTTPException(403, {"code": "admin_account", "message": "Tire a permissão de administrador antes de excluir."})
    await panel_actions.record(admin.id, "delete", target, _delete(target))
