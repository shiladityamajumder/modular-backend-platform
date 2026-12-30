"""Structured logs and Prometheus metrics."""

import logging
from typing import Any

import structlog
from prometheus_client import Counter, Gauge, Histogram

REQUESTS = Histogram(
    "http_request_seconds",
    "Time to answer a request",
    ["method", "route", "status"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)
JOBS = Counter("jobs", "Background jobs", ["kind", "outcome"])
JOBS_WAITING = Gauge("jobs_waiting", "Jobs that are due")
JOBS_OLDEST = Gauge("jobs_oldest_waiting_seconds", "How long the oldest one has waited")
JOBS_FAILED = Gauge("jobs_given_up", "Jobs that failed too often and need a person")
# Many with source=check mean that webhooks do not arrive.
PAYMENT_EVENTS = Counter(
    "payment_events",
    "Changes of a purchase, and how we learned about them",
    ["provider", "event", "source"],
)
PURCHASES_TO_REVIEW = Counter("purchases_to_review", "Payments that need a person", ["problem"])


def configure_logging(level: str, *, json: bool) -> None:
    shared: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
    ]
    # Tracebacks without local variables, which can contain private data.
    tail: list[Any] = (
        [
            structlog.processors.ExceptionRenderer(
                structlog.tracebacks.ExceptionDictTransformer(show_locals=False)
            ),
            structlog.processors.JSONRenderer(),
        ]
        if json
        else [structlog.dev.ConsoleRenderer(exception_formatter=structlog.dev.plain_traceback)]
    )
    structlog.configure(
        processors=[*shared, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )
    handler = logging.StreamHandler()
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=shared,
            processors=[structlog.stdlib.ProcessorFormatter.remove_processors_meta, *tail],
        )
    )
    logging.basicConfig(handlers=[handler], level=level, force=True)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logging.getLogger(name).handlers = []
        logging.getLogger(name).propagate = name != "uvicorn.access"  # we write our own
    logging.getLogger("httpx").setLevel(logging.WARNING)
