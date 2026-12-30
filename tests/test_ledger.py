"""The database itself protects the ledger, also from mistakes in our own code."""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.db import SessionLocal
from app.modules.ledger.service import balances, record


async def test_balances():
    async with SessionLocal.begin() as db:
        await record(db, "sale:1", "usd", {"bank": 1000, "anna": -900, "fees": -100})
        await record(db, "sale:2", "usd", {"bank": 500, "anna": -500, "fees": 0})
        await record(db, "sale:3", "inr", {"bank": 700, "anna": -700})
    async with SessionLocal() as db:
        assert await balances(db, "anna") == {"usd": -1400, "inr": -700}
        assert await balances(db, "nobody") == {}


@pytest.mark.parametrize("amounts", [{"bank": 1000, "anna": -999}, {"bank": 1000}, {}])
async def test_what_does_not_add_up_is_refused(amounts):
    with pytest.raises(IntegrityError, match="does not add up"):
        async with SessionLocal.begin() as db:
            await record(db, "sale:1", "usd", amounts)
    async with SessionLocal() as db:
        assert await balances(db, "bank") == {}


async def test_nothing_is_recorded_twice():
    async with SessionLocal.begin() as db:
        await record(db, "sale:1", "usd", {"bank": 1, "anna": -1})
    with pytest.raises(IntegrityError, match="reference"):
        async with SessionLocal.begin() as db:
            await record(db, "sale:1", "usd", {"bank": 1, "anna": -1})


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE ledger_entries SET amount_cents = 5 WHERE account = 'bank'",
        "DELETE FROM ledger_entries",
        "TRUNCATE ledger_transactions CASCADE",
        "UPDATE ledger_transactions SET currency = 'eur'",
    ],
)
async def test_history_cannot_be_changed(statement):
    async with SessionLocal.begin() as db:
        await record(db, "sale:1", "usd", {"bank": 1, "anna": -1})
    with pytest.raises(IntegrityError, match="cannot be changed"):
        async with SessionLocal.begin() as db:
            await db.execute(text(statement))
