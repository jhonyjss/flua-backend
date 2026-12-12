"""POST /api/reports — a report of a Flua reply, from inside the app (flueai-app
docs/specs/2026-12-12-plantao-reserva-e-denuncia.md; ADR 0005). The limits are the ones of flua_reports (flueai
migration 20261212_plantao_fallback_and_reports.sql), so a body the table would refuse gets 422 here instead."""
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, field_validator

# Postgres text takes no NUL character: a body with one gets 422 here, not 503 from the table.
NO_NUL = r"^[^\x00]*$"
FluaLine = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400, pattern=NO_NUL)]
Detail = Annotated[str, StringConstraints(strip_whitespace=True, max_length=120, pattern=NO_NUL)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000, pattern=NO_NUL)]


class FluaReportRequest(BaseModel):
    # Where the reply was heard: the guided lesson ("aula") or the Plantão.
    screen: Literal["aula", "plantao"]
    # The lesson's or the Plantão's session, when the app has one.
    sessionId: UUID | None = None
    # The lesson's title or the Plantão's topic.
    detail: Detail | None = None
    # The last lines Flua said, oldest first.
    fluaLines: list[FluaLine] = Field(max_length=5)
    reason: Literal["offensive", "wrong", "inappropriate", "other"]
    # What the learner wrote, if anything.
    note: Note | None = None

    @field_validator("detail", "note")
    @classmethod
    def _blank_is_empty(cls, value: str | None) -> str | None:
        return value or None


class FluaReportResponse(BaseModel):
    id: UUID
