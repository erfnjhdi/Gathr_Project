from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.errors import PROBLEM_STATUS, Problem, ProblemType
from app.domain.errors import DomainError

PROBLEM_JSON = "application/problem+json"


def request_id_of(request: Request) -> str:
    return getattr(request.state, "request_id", "req_unknown")


def problem_json(
    request: Request, problem_type: ProblemType, title: str, detail: str
) -> JSONResponse:
    status = PROBLEM_STATUS[problem_type]
    body = Problem(
        type=problem_type,
        title=title,
        status=status,
        detail=detail,
        request_id=request_id_of(request),
    )
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    return JSONResponse(
        body.model_dump(mode="json"), status_code=status, media_type=PROBLEM_JSON, headers=headers
    )


async def domain_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """One central mapping from a business-rule failure to the documented error shape."""
    assert isinstance(exc, DomainError)
    return problem_json(request, ProblemType(exc.code), exc.title, exc.detail)


def install_error_handlers(api: FastAPI) -> None:
    api.add_exception_handler(DomainError, domain_error_handler)
