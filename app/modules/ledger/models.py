import uuid

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, Entity


class Transaction(Entity):
    """Money that moved. A trigger in the first migration refuses one that does not add up."""

    __tablename__ = "ledger_transactions"

    # Unique, so the same sale can never be written twice, whatever else goes wrong.
    reference: Mapped[str] = mapped_column(unique=True)
    currency: Mapped[str]


class Entry(Base):
    """Positive amounts go into an account, and negative ones come out of it."""

    __tablename__ = "ledger_entries"

    transaction_id: Mapped[uuid.UUID] = mapped_column(ForeignKey(Transaction.id), primary_key=True)
    account: Mapped[str] = mapped_column(primary_key=True, index=True)
    amount_cents: Mapped[int] = mapped_column(BigInteger)

    __table_args__ = (CheckConstraint("amount_cents <> 0", name="not_zero"),)
