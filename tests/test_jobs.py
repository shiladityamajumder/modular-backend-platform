import asyncio

import pytest
from sqlalchemy import select, update

from app import jobs
from app.db import SessionLocal
from tests.conftest import make_due, work


@pytest.fixture
def ran(monkeypatch):
    """A job that writes down its number, and fails while there are errors left."""
    numbers = []
    numbers_errors = []

    async def note(number):
        numbers.append(number)
        await asyncio.sleep(0.01)
        if numbers_errors:
            raise numbers_errors.pop()

    monkeypatch.setitem(jobs._handlers, "note", note)
    note.numbers, note.errors = numbers, numbers_errors
    return note


async def add(*numbers):
    async with SessionLocal.begin() as db:
        for number in numbers:
            jobs.enqueue(db, "note", number=number)


async def only_job():
    async with SessionLocal() as db:
        return (await db.scalars(select(jobs.Job))).one()


async def test_parallel_workers_share_the_jobs(ran):
    await add(*range(40))
    assert (await jobs.backlog())[0] == 40
    await asyncio.gather(*(work() for _ in range(8)))
    assert sorted(ran.numbers) == list(range(40))
    assert await jobs.backlog() == (0, 0.0, 0)


async def test_a_job_needs_the_change_that_it_belongs_to(ran):
    async with SessionLocal() as db:
        jobs.enqueue(db, "note", number=1)
        await db.flush()
        await db.rollback()
    assert not await jobs.run_next()


async def test_a_failed_job_waits_longer_each_time(ran):
    await add(1)
    waits = []
    for _ in range(4):
        ran.errors.append(ValueError("private data"))
        await jobs.run_next()
        assert not await jobs.run_next()
        job = await only_job()
        waits.append((job.run_at - job.created_at).total_seconds())
        assert job.error == "ValueError"
        await make_due()
    assert waits == sorted(waits)
    assert waits[0] == pytest.approx(10, rel=0.4)
    await work()
    assert ran.numbers == [1] * 5
    assert await jobs.backlog() == (0, 0.0, 0)


async def test_giving_up(ran):
    await add(1)
    async with SessionLocal.begin() as db:
        await db.execute(update(jobs.Job).values(attempts=jobs.MAX_ATTEMPTS - 1))
    ran.errors.append(ValueError())
    await jobs.run_next()
    await make_due()
    assert not await jobs.run_next()
    assert await jobs.backlog() == (0, 0.0, 1)


async def test_a_worker_that_dies(ran, monkeypatch):
    """Its job becomes due again after the lease, and does not go on forever."""
    await add(1)
    await jobs._claim()
    assert not await jobs.run_next()
    await make_due()
    assert await jobs.run_next()
    assert ran.numbers == [1]
    await add(2)
    async with SessionLocal.begin() as db:
        await db.execute(update(jobs.Job).values(attempts=jobs.MAX_ATTEMPTS))
    await jobs.run_next()
    assert ran.numbers == [1]
    assert (await jobs.backlog())[2] == 1
