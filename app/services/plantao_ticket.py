"""Wallet media credentials stay server-readable only, even across Fly replicas."""
import json
from dataclasses import dataclass, field

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException

from app.core.config import get_settings

PREFIX = "pm1."
MAX_TICKET = 16384


def _key() -> Fernet:
    return Fernet(get_settings().plantao_media_key.encode("ascii"))


def configured() -> bool:
    try:
        _key()
    except (ValueError, TypeError):
        return False
    return True


@dataclass(frozen=True)
class Ticket:
    user_id: str
    session_id: str
    attempt_id: str
    provider: str
    model: str
    credential: str = field(repr=False)


def protect(result: dict, user_id: str, session_id: str, attempt_id: str) -> dict:
    """Postgres separately enforces one claim per issuance, including reconnects."""
    ticket = Ticket(user_id, session_id, attempt_id, result.get("provider", "openai"),
                    result["model"], result["clientSecret"])
    encrypted = PREFIX + _key().encrypt(json.dumps(vars(ticket)).encode()).decode()
    if len(encrypted) > MAX_TICKET:
        raise HTTPException(502, "Voice ticket unavailable")
    return {**result, "mediaRelay": True, "clientSecret": encrypted}


def read(value: str, user_id: str, provider: str) -> Ticket:
    if value.startswith(PREFIX) and len(value) <= MAX_TICKET:
        try:
            raw = _key().decrypt(value[len(PREFIX):].encode("ascii"), ttl=30)
            ticket = Ticket(**json.loads(raw))
            if ticket.user_id == user_id and ticket.provider == provider:
                return ticket
        except (InvalidToken, ValueError, TypeError):
            pass
    raise HTTPException(403, {"code": "invalid_media_ticket"})
