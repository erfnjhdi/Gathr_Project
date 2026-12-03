"""Logging setup: every log line, ours and the libraries', goes through structlog.

JSON in deployment, readable text in development. The request id is bound to a contextvar by
the request middleware, so any line logged while handling a request carries it.
"""

import logging
import sys

import structlog

FRAMEWORK_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")


class _StdoutHandler(logging.StreamHandler):
    """Writes to whatever `sys.stdout` is at the moment of each line (like logging.lastResort)."""

    def __init__(self) -> None:
        logging.Handler.__init__(self)

    @property
    def stream(self):  # type: ignore[override]
        return sys.stdout


def configure_logging(level: str = "INFO", json_logs: bool = False) -> None:
    shared = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
    ]
    renderer = structlog.processors.JSONRenderer() if json_logs else structlog.dev.ConsoleRenderer()
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared,  # lines from plain `logging` get the same fields
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.format_exc_info,
            renderer,
        ],
    )
    structlog.configure(
        processors=[*shared, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )
    handler = _StdoutHandler()
    handler.setFormatter(formatter)

    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    for name in FRAMEWORK_LOGGERS:  # uvicorn would otherwise print its own, unstructured lines
        framework = logging.getLogger(name)
        framework.handlers.clear()
        framework.propagate = True
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)  # the access log is ours
