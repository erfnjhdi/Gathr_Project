"""Background loop: expire overdue seat offers and promote the next student.

`make worker` runs this together with the email dispatcher (see worker/main.py). `make sweep`
runs one tick on its own. Safe to run more than once at the same time.
"""

import argparse
import logging
import time
from datetime import timedelta

from app.core.config import get_settings
from app.data.session import get_session_factory
from app.services.promotion import OfferPolicy, PromotionService, SweepResult

log = logging.getLogger("gathr.sweeper")


def run_once() -> SweepResult:
    settings = get_settings()
    with get_session_factory()() as session:
        service = PromotionService(
            session,
            policy=OfferPolicy(
                window=timedelta(hours=settings.offer_window_hours),
                floor=timedelta(minutes=settings.offer_floor_minutes),
            ),
            idempotency_ttl=timedelta(hours=settings.idempotency_ttl_hours),
        )
        return service.sweep_expired_offers()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="run one tick and exit")
    args = parser.parse_args()
    logging.basicConfig(level=get_settings().log_level)

    interval = get_settings().sweep_interval_seconds
    while True:
        try:
            result = run_once()
            log.info("sweep: %s expired, %s keys purged", result.expired, result.purged_keys)
        except Exception:
            log.exception("sweep tick failed")  # keep the loop alive; the next tick retries
        if args.once:
            return
        time.sleep(interval)


if __name__ == "__main__":
    main()
