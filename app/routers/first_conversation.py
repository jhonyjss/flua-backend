"""The public voice endpoint cannot impersonate a learner or use a paid plan."""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response, WebSocket
from pydantic import UUID4, BaseModel, ConfigDict, Field

from app.core.auth import AuthUser
from app.core.rate_limit import rate_limited
from app.routers.private_voice import PrivateVoiceRoute
from app.services import first_conversation as guest
from app.services.plantao_wallet import PRIVATE

router = APIRouter(prefix="/api/first-conversation", tags=["first-conversation"], route_class=PrivateVoiceRoute)
claim_guard = rate_limited("first_claim", max_requests=10, window_seconds=60)


class FirstSession(BaseModel):
    model_config = ConfigDict(extra="forbid")
    installationId: UUID4
    goal: Literal["interview", "travel", "conversation", "beginner", "advanced"]
    consentVersion: Literal["first-conversation-v1"]


class FirstClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sessionId: UUID4
    claimToken: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$", repr=False)


@router.post("/session")
async def session(request: Request, response: Response, body: FirstSession):
    response.headers.update(PRIVATE)
    return await guest.issue(request, str(body.installationId), body.goal, body.consentVersion)


@router.websocket("/live")
async def live(websocket: WebSocket):
    await guest.relay(websocket)


@router.post("/claim")
async def claim(body: FirstClaim, response: Response, user: Annotated[AuthUser, Depends(claim_guard)]):
    response.headers.update(PRIVATE)
    return await guest.claim(user, str(body.sessionId), body.claimToken)
