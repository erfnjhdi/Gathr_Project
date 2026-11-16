import secrets

USER = "usr"
WORKSHOP = "wsp"
ENROLMENT = "enr"
OUTBOX = "obx"


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"
