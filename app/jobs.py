"""Background jobs, stored in PostgreSQL.

A job is added in the same transaction as the change that needs it, so neither exists without
the other. Workers claim jobs with SKIP LOCKED. Claiming moves `run_at` past the longest time
that a job may take: if the worker dies, the job simply becomes due again.
"""

import asyncio
import random
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import Index, delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Entity, SessionLocal
from app.observability import JOBS

logger = structlog.get_logger(__name__)

TIMEOUT = timedelta(minutes=2)
LEASE = TIMEOUT + timedelta(minutes=1)
# About 13 hours in total: long enough for an outage of a provider, and shorter than the
# 24 hours for which payment providers remember idempotency keys.
MAX_ATTEMPTS = 20
LONGEST_WAIT_SECONDS = 3600


class Job(Entity):
    __tablename__ = "jobs"

    kind: Mapped[str]
    payload: Mapped[dict[str, Any]]
    attempts: Mapped[int] = mapped_column(default=0)
    run_at: Mapped[datetime] = mapped_column(server_default=func.now())
    failed_at: Mapped[datetime | None]
    error: Mapped[str | None]

    __table_args__ = (Index("ix_jobs_due", "run_at", postgresql_where=text("failed_at IS NULL")),)


type Handler = Callable[..., Awaitable[None]]
_handlers: dict[str, Handler] = {}
housekeeping: list[Callable[[], Awaitable[None]]] = []
"""Functions that every worker calls about four times a minute."""


def job(kind: str) -> Callable[[Handler], Handler]:
    """Register a handler. It can run more than once, so it must check what is already done."""

    def register(handler: Handler) -> Handler:
        _handlers[kind] = handler
        return handler

    return register


def enqueue(db: AsyncSession, kind: str, **payload: Any) -> None:
    """Add a job to the current transaction."""
    db.add(Job(kind=kind, payload=payload))


async def _claim() -> Job | None:
    due = (
        select(Job.id)
        .where(Job.failed_at.is_(None), Job.run_at <= func.now())
        .order_by(Job.run_at)
        .limit(1)
        .with_for_update(skip_locked=True)
        .scalar_subquery()
    )
    async with SessionLocal.begin() as db:
        claimed = await db.scalars(
            update(Job)
            .where(Job.id == due)
            .values(attempts=Job.attempts + 1, run_at=func.now() + LEASE)
            .returning(Job)
        )
        return claimed.one_or_none()


async def run_next() -> bool:
    """Run one job that is due. Return False if there is none."""
    claimed = await _claim()
    if claimed is None:
        return False
    log = logger.bind(job=claimed.kind, job_id=str(claimed.id), attempt=claimed.attempts)
    # Ignore the outcome if the lease ran out and another worker has claimed the job since.
    mine = (Job.id == claimed.id, Job.attempts == claimed.attempts)
    try:
        if claimed.attempts > MAX_ATTEMPTS:  # the worker died every time
            raise TimeoutError
        async with asyncio.timeout(TIMEOUT.total_seconds()):
            await _handlers[claimed.kind](**claimed.payload)
    except Exception as error:
        final = claimed.attempts >= MAX_ATTEMPTS
        JOBS.labels(claimed.kind, "failed" if final else "retried").inc()
        log.warning("job_failed", final=final, exc_info=True)
        wait = min(5 * 2**claimed.attempts, LONGEST_WAIT_SECONDS) * random.uniform(0.8, 1.2)  # noqa: S311
        result = update(Job).values(
            error=type(error).__name__,  # the message can quote private data
            failed_at=func.now() if final else None,
            run_at=func.now() + timedelta(seconds=wait),
        )
        async with SessionLocal.begin() as db:
            await db.execute(result.where(*mine))
        return True
    async with SessionLocal.begin() as db:
        await db.execute(delete(Job).where(*mine))
    JOBS.labels(claimed.kind, "done").inc()
    log.info("job_done")
    return True


async def backlog() -> tuple[int, float, int]:
    """How many jobs are due, how many seconds the oldest has waited, and how many gave up."""
    due = (Job.failed_at.is_(None)) & (Job.run_at <= func.now())
    oldest = func.extract("epoch", func.now() - func.min(Job.run_at).filter(due))
    failed = func.count().filter(Job.failed_at.is_not(None))
    async with SessionLocal() as db:
        row = (await db.execute(select(func.count().filter(due), oldest, failed))).one()
    return row[0], float(row[1] or 0), row[2]
