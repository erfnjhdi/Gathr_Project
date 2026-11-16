from enum import Enum

from pydantic import BaseModel, Field


class ProblemType(str, Enum):
    """Stable machine-readable error identifiers. Clients branch on these, not on status."""

    bad_request = "bad_request"
    validation_error = "validation_error"
    idempotency_key_reuse = "idempotency_key_reuse"
    invalid_credentials = "invalid_credentials"
    unauthorized = "unauthorized"
    forbidden = "forbidden"
    not_found = "not_found"
    # The 409 family: same status, distinguished by type.
    workshop_full = "workshop_full"
    waitlist_full = "waitlist_full"
    already_enrolled = "already_enrolled"
    offer_not_available = "offer_not_available"
    workshop_closed = "workshop_closed"
    email_taken = "email_taken"
    rate_limited = "rate_limited"
    internal_error = "internal_error"
    not_implemented = "not_implemented"


class Problem(BaseModel):
    """The single error shape for every non-2xx response (application/problem+json)."""

    type: ProblemType = Field(description="Stable error identifier.", examples=["workshop_full"])
    title: str = Field(examples=["Workshop is full"])
    status: int = Field(examples=[409])
    detail: str = Field(
        examples=["All seats are taken and the caller did not accept the waitlist."]
    )
    request_id: str = Field(
        description="Correlation id. Same value as the X-Request-ID response header.",
        examples=["req_0d4c9e1f2a7b"],
    )


def problem_response(description: str) -> dict:
    return {"model": Problem, "description": description}


# Reusable response blocks, merged into each route's `responses`.
R400 = {400: problem_response("Malformed request (for example, invalid JSON).")}
R401 = {401: problem_response("Missing, invalid or expired token.")}
R403 = {403: problem_response("Authenticated, but not allowed to perform this action.")}
R404 = {
    404: problem_response(
        "Unknown id, or an id the caller may not see (foreign ids are reported as 404, never 403)."
    )
}
R422 = {422: problem_response("Well-formed JSON that fails validation.")}
R429 = {429: problem_response("Rate limited. See the Retry-After header.")}
R500 = {500: problem_response("Unexpected server error. Never includes a stack trace.")}
