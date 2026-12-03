import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.routing import Match

from app.api.errors import PROBLEM_STATUS, Problem, ProblemType
from app.core.ratelimit import RateLimited
from app.domain.errors import DomainError

PROBLEM_JSON = "application/problem+json"
MAX_DETAIL = 500

log = logging.getLogger("gathr.errors")


def request_id_of(request: Request) -> str:
    return getattr(request.state, "request_id", "req_unknown")


def problem_json(
    request: Request,
    problem_type: ProblemType,
    title: str,
    detail: str,
    status: int | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    status = status or PROBLEM_STATUS[problem_type]
    rid = request_id_of(request)
    body = Problem(type=problem_type, title=title, status=status, detail=detail, request_id=rid)
    out = {"X-Request-ID": rid, **(headers or {})}  # set here too: 500s skip the middleware
    if status == 401:
        out["WWW-Authenticate"] = "Bearer"
    return JSONResponse(
        body.model_dump(mode="json"), status_code=status, media_type=PROBLEM_JSON, headers=out
    )


async def domain_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """One central mapping from a business-rule failure to the documented error shape."""
    assert isinstance(exc, DomainError)
    return problem_json(request, ProblemType(exc.code), exc.title, exc.detail)


async def rate_limited_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RateLimited)
    return problem_json(
        request,
        ProblemType.rate_limited,
        "Too many requests",
        f"Slow down and retry in {exc.retry_after} seconds.",
        headers={"Retry-After": str(exc.retry_after)},
    )


async def validation_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    errors = exc.errors()
    if any(e["type"] == "json_invalid" for e in errors):
        return problem_json(
            request, ProblemType.bad_request, "Malformed request", "Request body is not valid JSON."
        )
    # Location and message only. The submitted value is never echoed (it may be a password).
    parts = [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in errors[:10]]
    detail = "; ".join(parts)[:MAX_DETAIL]
    return problem_json(request, ProblemType.validation_error, "Validation failed", detail)


PROBED_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")


def allowed_methods(request: Request) -> str:
    """Every method that would match this path. Starlette alone reports only one route's."""
    allowed = []
    for method in PROBED_METHODS:
        scope = {**request.scope, "method": method}
        if any(route.matches(scope)[0] == Match.FULL for route in request.app.router.routes):
            allowed.append(method)
            if method == "GET":
                allowed.append("HEAD")
    return ", ".join(allowed)


async def http_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Routing errors (404, 405) and the 501 stubs, in the same shape as everything else."""
    assert isinstance(exc, StarletteHTTPException)
    headers = {"Allow": allowed_methods(request)} if exc.status_code == 405 else {}
    if exc.status_code == 404:
        return problem_json(request, ProblemType.not_found, "Not found", "Resource not found.")
    if exc.status_code == 405:
        return problem_json(
            request,
            ProblemType.bad_request,
            "Method not allowed",
            "This method is not allowed for this resource.",
            status=405,
            headers=headers,
        )
    if exc.status_code == 501:
        return problem_json(
            request, ProblemType.not_implemented, "Not implemented", "Not implemented yet."
        )
    kind = ProblemType.internal_error if exc.status_code >= 500 else ProblemType.bad_request
    return problem_json(
        request, kind, "Request failed", "The request could not be processed.", exc.status_code
    )


async def database_unavailable_handler(request: Request, exc: Exception) -> JSONResponse:
    log.error("database unavailable request_id=%s: %s", request_id_of(request), exc.__class__)
    return problem_json(
        request,
        ProblemType.internal_error,
        "Service unavailable",
        "The service is temporarily unavailable. Try again shortly.",
        status=503,
        headers={"Retry-After": "5"},
    )


async def unexpected_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Last resort: log the details with the request id, tell the client nothing internal."""
    log.error("unhandled error request_id=%s", request_id_of(request), exc_info=exc)
    return problem_json(
        request, ProblemType.internal_error, "Internal error", "An unexpected error occurred."
    )


def install_error_handlers(api: FastAPI) -> None:
    api.add_exception_handler(DomainError, domain_error_handler)
    api.add_exception_handler(RateLimited, rate_limited_handler)
    api.add_exception_handler(RequestValidationError, validation_error_handler)
    api.add_exception_handler(StarletteHTTPException, http_error_handler)
    for db_error in (OperationalError, InterfaceError, PoolTimeout):
        api.add_exception_handler(db_error, database_unavailable_handler)
    api.add_exception_handler(Exception, unexpected_error_handler)
