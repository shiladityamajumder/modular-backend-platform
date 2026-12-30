import uuid
from datetime import datetime
from typing import Literal

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Entity, now
from app.modules.accounts.models import Seller
from app.modules.catalog.models import Product

Status = Literal["pending", "paid", "expired", "refunding", "refunded", "review"]


class Purchase(Entity):
    """One sale, with its own copy of the title and the price, because those can change."""

    __tablename__ = "purchases"

    product_id: Mapped[uuid.UUID] = mapped_column(ForeignKey(Product.id), index=True)
    seller_id: Mapped[uuid.UUID] = mapped_column(ForeignKey(Seller.id), index=True)
    email: Mapped[str]
    title: Mapped[str]
    amount_cents: Mapped[int] = mapped_column(BigInteger)
    fee_cents: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str]
    idempotency_key: Mapped[str] = mapped_column(unique=True)

    status: Mapped[Status] = mapped_column(String, default="pending")
    problem: Mapped[str | None]  # why a person should look at it
    expires_at: Mapped[datetime]
    checked_at: Mapped[datetime] = mapped_column(default=now)

    # The company that has the money. It stays the same when the platform moves to another one.
    provider: Mapped[str]
    checkout_ref: Mapped[str | None]
    checkout_url: Mapped[str | None]
    payment_ref: Mapped[str | None]
    refund_attempt: Mapped[int] = mapped_column(default=0)

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'paid', 'expired', 'refunding', 'refunded', 'review')",
            name="status",
        ),
        CheckConstraint("fee_cents BETWEEN 0 AND amount_cents", name="fee"),
        Index("uq_purchases_payment", "provider", "payment_ref", unique=True),
        Index(
            "ix_purchases_open",
            "checked_at",
            postgresql_where=text("status IN ('pending', 'refunding')"),
        ),
    )
