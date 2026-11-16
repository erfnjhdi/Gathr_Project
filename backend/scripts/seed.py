"""Create dev users (admin, instructor, two students). Refuses to run in production.

    python scripts/seed.py

Password comes from SEED_PASSWORD; if unset a random one is generated and printed once.
"""

import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # run from any directory

from app.core.config import get_settings  # noqa: E402
from app.data.seed import SEED_USERS, seed_users  # noqa: E402
from app.data.session import session_scope  # noqa: E402


def main() -> int:
    settings = get_settings()
    if settings.env == "production":
        print("Refusing to seed in production.")
        return 1
    password = settings.seed_password or secrets.token_urlsafe(12)
    with session_scope() as session:
        created = seed_users(session, password)
    if not created:
        print("Seed users already exist; nothing to do.")
        return 0
    print(f"Created: {', '.join(created)}")
    if not settings.seed_password:
        print(f"Generated password (shown once): {password}")
    print(f"Seed accounts: {', '.join(email for email, _, _ in SEED_USERS)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
