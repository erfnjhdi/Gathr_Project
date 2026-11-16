from typing import Annotated

from fastapi import Header, HTTPException, Path
from fastapi.security import HTTPBearer

from app.api.schemas import ENROLMENT_ID_PATTERN, WORKSHOP_ID_PATTERN

# Declares the bearer scheme in the contract. Real verification arrives in A5.
bearer = HTTPBearer(auto_error=False, scheme_name="bearerAuth", bearerFormat="JWT")

IdempotencyKey = Annotated[
    str,
    Header(
        alias="Idempotency-Key",
        min_length=1,
        max_length=255,
        description="Client-generated unique key. A retry with the same key and body replays "
        "the original result instead of repeating the operation.",
        examples=["8c1f2e40-5b9a-4d2c-91ab-7e0d3f6a1b22"],
    ),
]

WorkshopId = Annotated[str, Path(pattern=WORKSHOP_ID_PATTERN, examples=["wsp_7f3a"])]
EnrolmentId = Annotated[str, Path(pattern=ENROLMENT_ID_PATTERN, examples=["enr_4b91"])]


def not_implemented() -> None:
    """A2 stub body. Replaced by service calls in later steps."""
    raise HTTPException(status_code=501, detail="Not implemented yet")
