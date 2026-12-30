"""Double-entry bookkeeping: what enters one account leaves another, so every transaction adds
up to zero. Nothing is ever changed or deleted. A mistake is corrected with a new transaction.
"""

from collections.abc import Mapping

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.ledger.models import Entry, Transaction


async def record(
    db: AsyncSession, reference: str, currency: str, amounts: Mapping[str, int]
) -> None:
    """Write one transaction. The database checks it when the caller commits."""
    transaction = Transaction(reference=reference, currency=currency)
    db.add(transaction)
    await db.flush()
    db.add_all(
        Entry(transaction_id=transaction.id, account=account, amount_cents=amount)
        for account, amount in amounts.items()
        if amount
    )
    await db.flush()


async def balances(db: AsyncSession, account: str) -> dict[str, int]:
    """What an account contains, for each currency."""
    rows = await db.execute(
        select(Transaction.currency, func.sum(Entry.amount_cents))
        .join(Transaction, Transaction.id == Entry.transaction_id)
        .where(Entry.account == account)
        .group_by(Transaction.currency)
    )
    return {currency: int(amount) for currency, amount in rows}
