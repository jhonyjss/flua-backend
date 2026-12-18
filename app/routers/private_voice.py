from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

from app.services import plantao_wallet


class PrivateVoiceRoute(APIRoute):
    """Never echo an invalid voice requests, including topics, names, SDP offers and tickets."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def private(request: Request):
            try:
                return await handler(request)
            except RequestValidationError:
                raise HTTPException(422, {"code": "invalid_request"}, headers=plantao_wallet.PRIVATE) from None
            except HTTPException as exc:
                exc.headers = {**(exc.headers or {}), **plantao_wallet.PRIVATE}
                raise

        return private
