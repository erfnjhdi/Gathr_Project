"""The background worker: sends queued emails and sweeps expired seat offers.

`make worker` runs it until stopped, `make worker-once` runs one tick of each and exits.
Several workers may run at once: emails are claimed with SKIP LOCKED and every expiry
re-checks its state under the workshop lock.
"""

import argparse
import logging
import time
from datetime import timedelta

from app.core.config import Settings, get_settings
from app.data.session import get_session_factory
from app.services.outbox import DispatchResult, OutboxDispatcher, RetryPolicy
from app.services.promotion import OfferPolicy
from app.worker import sweeper
from app.worker.senders import build_sender

log = logging.getLogger("gathr.worker")


def build_dispatcher(settings: Settings) -> OutboxDispatcher:
    return OutboxDispatcher(
        get_session_factory(),
        build_sender(settings),
        policy=RetryPolicy(
            send_attempts=settings.mail_send_attempts,
            max_attempts=settings.mail_max_attempts,
            backoff_base=timedelta(seconds=settings.mail_backoff_base_seconds),
            claim_timeout=timedelta(seconds=settings.mail_claim_timeout_seconds),
        ),
        offer_policy=OfferPolicy(
            window=timedelta(hours=settings.offer_window_hours),
            floor=timedelta(minutes=settings.offer_floor_minutes),
        ),
        batch_size=settings.outbox_batch_size,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="one tick of each job, then exit")
    args = parser.parse_args()
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )

    dispatcher = build_dispatcher(settings)
    log.info("worker started (mail backend: %s)", settings.mail_backend)
    last_sweep = float("-inf")
    while True:
        try:
            result = dispatcher.run_once()  # also reclaims rows a crashed worker left in flight
            if result != DispatchResult():
                log.info("outbox: %s", result)
        except Exception:
            log.exception("outbox tick failed")  # the next tick retries
        if time.monotonic() - last_sweep >= settings.sweep_interval_seconds or args.once:
            last_sweep = time.monotonic()
            try:
                swept = sweeper.run_once()
                if swept.expired or swept.purged_keys:
                    log.info("sweep: %s", swept)
            except Exception:
                log.exception("sweep tick failed")
        if args.once:
            return
        time.sleep(settings.outbox_poll_seconds)


if __name__ == "__main__":
    main()
