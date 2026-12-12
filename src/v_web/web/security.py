from collections.abc import Callable, Coroutine
from typing import Any, cast

from fastapi import Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

PRIVATE_HEADERS = {
    "Cache-Control": "no-store",
    # Verification links carry single-use tokens; never leak them through referrers.
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'self'; form-action 'self'; "
        "frame-ancestors 'none'; base-uri 'none'"
    ),
}


class PrivateRoute(APIRoute):
    """Route class that marks every response as private and uncacheable."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def private_handler(request: Request) -> Response:
            response = await handler(request)
            response.headers.update(PRIVATE_HEADERS)
            return response

        return private_handler


async def request_validation_error_handler(_request: Request, error: Exception) -> JSONResponse:
    """Report which fields failed without echoing submitted values or messages.

    FastAPI's default response includes each rejected input, which would leak
    passwords, and messages that may quote the input.
    """
    # Starlette types handlers with the base `Exception`; this one is registered only for
    # `RequestValidationError`, so the narrowing is safe.
    validation_error = cast(RequestValidationError, error)
    detail = [
        {"loc": list(item.get("loc", ())), "type": str(item.get("type", "invalid"))}
        for item in validation_error.errors()
    ]
    return JSONResponse({"detail": detail}, status_code=422)
