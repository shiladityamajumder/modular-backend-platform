"""What happens around every request."""

import re
import time
import uuid

import structlog
from starlette.exceptions import HTTPException
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.observability import REQUESTS

PLAIN_HEADERS = [
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
]

logger = structlog.get_logger("app.access")
_SAFE_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")


def _pattern(scope: Scope) -> str:
    """Turn `/products/0197...` into `/products/{product_id}`, or metrics would never end."""
    if isinstance(scope.get("endpoint"), StaticFiles) or "endpoint" not in scope:
        return "other"
    names = {str(value): f"{{{name}}}" for name, value in scope.get("path_params", {}).items()}
    return "/".join(names.get(part, part) for part in scope["path"].split("/"))


class RequestMiddleware:
    """Give each request an id, one log line, one measurement, a size limit and safe headers."""

    def __init__(self, app: ASGIApp, max_body_bytes: int, upload_origin: str) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes
        # The page sends files directly to the storage, so it needs permission to do that.
        self.policy = (
            f"default-src 'self'; connect-src {' '.join(("'self'", upload_origin)).strip()}; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        ).encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"].startswith(("/health", "/metrics")):
            await self.app(scope, receive, send)
            return
        supplied = dict(scope["headers"]).get(b"x-request-id", b"").decode("latin-1")
        request_id = supplied if _SAFE_ID.fullmatch(supplied) else uuid.uuid4().hex
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)
        started = time.perf_counter()
        status = 500
        received = 0
        # app/files.py has its own limit.
        limit = float("inf") if scope["path"].startswith("/files/") else self.max_body_bytes

        async def receive_limited() -> Message:
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > limit:
                raise HTTPException(413, "The request is too large.")
            return message

        async def send_with_headers(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message["headers"].append((b"x-request-id", request_id.encode()))
                message["headers"].extend(PLAIN_HEADERS)
                if scope["path"] != "/docs":  # Swagger UI loads its files from a CDN
                    message["headers"].append((b"content-security-policy", self.policy))
                if scope["path"].startswith("/api"):
                    message["headers"].append((b"cache-control", b"no-store"))
            await send(message)

        try:
            await self.app(scope, receive_limited, send_with_headers)
        finally:
            seconds = time.perf_counter() - started
            REQUESTS.labels(scope["method"], _pattern(scope), status).observe(seconds)
            logger.info(
                "request",
                method=scope["method"],
                path=scope["path"],
                status=status,
                ms=round(seconds * 1000, 1),
            )
