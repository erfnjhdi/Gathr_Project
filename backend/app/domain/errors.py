class DomainError(Exception):
    """Base for every business-rule failure. `code` matches the contract's problem type."""

    code = "internal_error"
    title = "Error"

    def __init__(self, detail: str | None = None) -> None:
        self.detail = detail or self.title
        super().__init__(self.detail)


class ValidationFailed(DomainError):
    code = "validation_error"
    title = "Validation failed"


class InvalidCredentials(DomainError):
    code = "invalid_credentials"
    title = "Invalid credentials"


class Unauthorized(DomainError):
    code = "unauthorized"
    title = "Authentication required"


class Forbidden(DomainError):
    code = "forbidden"
    title = "Not allowed"


class NotFound(DomainError):
    code = "not_found"
    title = "Not found"


class IdempotencyKeyReuse(DomainError):
    code = "idempotency_key_reuse"
    title = "Idempotency key reused with a different request"


class EmailTaken(DomainError):
    code = "email_taken"
    title = "Email already registered"


class WorkshopFull(DomainError):
    code = "workshop_full"
    title = "Workshop is full"


class WaitlistFull(DomainError):
    code = "waitlist_full"
    title = "Waitlist is full"


class AlreadyEnrolled(DomainError):
    code = "already_enrolled"
    title = "Already enrolled"


class OfferNotAvailable(DomainError):
    code = "offer_not_available"
    title = "No seat offer available"


class WorkshopClosed(DomainError):
    code = "workshop_closed"
    title = "Workshop is closed"
