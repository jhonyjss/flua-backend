from typing import Literal

from pydantic import BaseModel

PlantaoLevel = Literal["starting", "basic", "intermediate", "advanced"]


class PlantaoContext(BaseModel):
    """What the app's central tab button opens, and what the Plantão form shows."""

    destination: Literal["form", "plans"]
    # The one-time free minutes left, for accounts without a subscription; None for subscribers and admins.
    freeSecondsRemaining: int | None
    # The month's pool of Flua minutes left, for subscribers; None for everyone else.
    monthSecondsRemaining: int | None
    lastLevel: PlantaoLevel | None
    lastTopic: str | None
    lastTopics: list[str]
