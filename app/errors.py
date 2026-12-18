"""The answer to a request that crashed."""

from fastapi import Request
from fastapi.responses import PlainTextResponse

from app.security import apply_headers


async def server_error(request: Request, exc: Exception) -> PlainTextResponse:
    """Answer a crashed request with a plain 500 that still has the headers and its ID.

    Starlette answers an unhandled exception in its outermost layer, outside
    the middleware that adds the security headers and the request ID, so the
    answer would otherwise go out without them. The crash itself is logged,
    with the ID, by log_request in app/logs.py, and Starlette still raises it
    after this answer is sent, so the server's own error report is unchanged.
    The body stays the plain text FastAPI sends by default, which names
    nothing about the request.
    """
    response = PlainTextResponse("Internal Server Error", status_code=500)
    apply_headers(response, request.url.path)
    sent_id = getattr(request.state, "request_id", None)
    if sent_id is not None:
        response.headers["X-Request-ID"] = sent_id
    return response
