from fastapi import APIRouter

from app.api.deps import not_implemented
from app.api.errors import R400, R422, R429, R500, problem_response
from app.api.schemas import SignupRequest, TokenRequest, TokenResponse, UserOut

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post(
    "/signup",
    response_model=UserOut,
    status_code=201,
    summary="Create a student account",
    description="Public signup always creates a student. Instructors and admins are provisioned "
    "out of band; a role field is never accepted.",
    responses={
        409: problem_response("Email already registered (type email_taken)."),
        **R400,
        **R422,
        **R429,
        **R500,
    },
)
def signup(body: SignupRequest) -> UserOut:
    not_implemented()


@router.post(
    "/token",
    response_model=TokenResponse,
    summary="Exchange credentials for a JWT",
    responses={
        401: problem_response("Wrong email or password (type invalid_credentials)."),
        **R400,
        **R422,
        **R429,
        **R500,
    },
)
def issue_token(body: TokenRequest) -> TokenResponse:
    not_implemented()
