"""The backend's clock, in one place, so a test can move it instead of waiting for it."""
from datetime import UTC, datetime


def now() -> datetime:
    return datetime.now(UTC)
