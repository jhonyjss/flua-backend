"""In-memory sliding-window rate limiter (parity with server/utils/rateLimiter.ts).

Single-instance only — swap for Redis when running multiple replicas. Each Fly machine counts on its own and a
deploy starts from zero, so a daily ceiling here is a brake on runaway spend, not an exact quota.
"""
import time
from collections import defaultdict

from fastapi import Depends, HTTPException, status

from app.core.auth import AuthUser, get_account, get_current_user

DAY_SECONDS = 86_400
TOO_MANY = "Muitas requisições. Tente novamente em instantes."
DAY_IS_OVER = "Limite diário atingido. Tente novamente amanhã."

_store: dict[str, list[float]] = defaultdict(list)
_spent: dict[str, list[tuple[float, int]]] = defaultdict(list)


def check_rate_limit(key: str, max_requests: int, window_seconds: float) -> bool:
    """True when the request is allowed; records the hit when allowed."""
    now = time.monotonic()
    timestamps = [ts for ts in _store[key] if now - ts < window_seconds]
    if len(timestamps) >= max_requests:
        _store[key] = timestamps
        return False
    timestamps.append(now)
    _store[key] = timestamps
    return True


def spend(key: str, amount: int, limit: int, window_seconds: float = DAY_SECONDS) -> bool:
    """As check_rate_limit, for a cost that differs per request (spoken characters): True when `amount` still fits."""
    now = time.monotonic()
    kept = [(at, cost) for at, cost in _spent[key] if now - at < window_seconds]
    fits = sum(cost for _, cost in kept) + amount <= limit
    _spent[key] = [*kept, (now, amount)] if fits else kept
    return fits


def give_back(key: str, amount: int) -> None:
    """Correct an amount spent on an estimate; a negative one charges more."""
    _spent[key].append((time.monotonic(), -amount))


def reset_rate_limits() -> None:
    """Test helper."""
    _store.clear()
    _spent.clear()


def rate_limited(
    name: str, max_requests: int, window_seconds: float, *, allow_blocked: bool = False, per_day: int | None = None,
):
    """Dependency factory: per-user rate limit for a route group. `allow_blocked`: see get_account.
    `per_day`: also a daily ceiling, for the routes that pay a provider on each request."""

    async def dependency(user: AuthUser = Depends(get_account if allow_blocked else get_current_user)) -> AuthUser:
        if not check_rate_limit(f"{name}:{user.id}", max_requests, window_seconds):
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, TOO_MANY)
        if per_day is not None and not check_rate_limit(f"{name}:day:{user.id}", per_day, DAY_SECONDS):
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, DAY_IS_OVER)
        return user

    return dependency
