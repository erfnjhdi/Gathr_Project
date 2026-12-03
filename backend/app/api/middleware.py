import re
import secrets
import time

import structlog
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.error_handlers import problem_json
from app.api.errors import ProblemType

# Only accept a client-supplied id if it is short and boring (no log injection).
SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")


access_log = structlog.get_logger("gathr.access")
PROBE_PATHS = {"/healthz", "/readyz"}


class RequestIdMiddleware:
    """Gives every request a correlation id and logs it.

    The id is in `scope["state"]["request_id"]`, the X-Request-ID header, the error body and
    (bound to a contextvar) every log line written while the request is handled.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        if "request_id" in scope.get("state", {}):
            # Already assigned by an outer app (the mounted API under the root app): keep it,
            # otherwise the outer layer would overwrite the header with a different id.
            await self.app(scope, receive, send)
            return

        incoming = dict(scope["headers"]).get(b"x-request-id", b"").decode("latin-1")
        request_id = incoming if SAFE_REQUEST_ID.match(incoming) else f"req_{secrets.token_hex(6)}"
        scope.setdefault("state", {})["request_id"] = request_id
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)

        status = 500  # what the client sees if the app dies before answering
        started = time.perf_counter()

        async def send_with_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            quiet = scope["path"] in PROBE_PATHS  # orchestrator polls would drown the log
            (access_log.debug if quiet else access_log.info)(
                "request",
                method=scope["method"],
                path=scope["path"],
                status=status,
                duration_ms=round((time.perf_counter() - started) * 1000, 1),
            )


MAX_BODY_BYTES = 64 * 1024  # every real request body here is a few hundred bytes
BODY_METHODS = {"POST", "PUT", "PATCH"}


class BodyLimitMiddleware:
    """Refuses a request body over `max_bytes` with 413 before any handler or parser sees it.

    A declared Content-Length is checked first. Otherwise (chunked uploads, or a client that
    lies) the body is read up to the limit, then replayed to the app.
    """

    def __init__(self, app: ASGIApp, max_bytes: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in BODY_METHODS:
            await self.app(scope, receive, send)
            return

        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > self.max_bytes:
            await self._refuse(scope, receive, send)
            return

        chunks: list[Message] = []
        size = 0
        while True:
            message = await receive()
            if message["type"] != "http.request":  # the client went away
                return
            chunks.append(message)
            size += len(message.get("body", b""))
            if size > self.max_bytes:
                await self._refuse(scope, receive, send)
                return
            if not message.get("more_body", False):
                break

        replay = iter(chunks)

        async def replayed() -> Message:
            return next(replay, {"type": "http.request", "body": b"", "more_body": False})

        await self.app(scope, replayed, send)

    async def _refuse(self, scope: Scope, receive: Receive, send: Send) -> None:
        response = problem_json(
            Request(scope),
            ProblemType.payload_too_large,
            "Request body too large",
            f"The request body may be at most {self.max_bytes} bytes.",
            headers={"Connection": "close"},
        )
        await response(scope, receive, send)
