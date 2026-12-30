"""What the platform needs from a payment company. Each provider translates this to its API."""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


class ProviderUnavailable(Exception):  # noqa: N818 - says what it is
    """No useful answer. The request may have worked, so repeat it with the same key."""


class ProviderRefused(Exception):  # noqa: N818
    """The provider understood the request and said no. Repeating it cannot help."""


class InvalidWebhook(Exception):  # noqa: N818
    """Not signed by the provider."""


@dataclass(frozen=True)
class Order:
    id: uuid.UUID
    title: str
    amount_cents: int
    currency: str
    email: str
    expires_at: datetime
    return_url: str


@dataclass(frozen=True)
class Checkout:
    ref: str
    url: str


@dataclass(frozen=True)
class Paid:
    order_id: uuid.UUID
    payment_ref: str
    amount_cents: int
    currency: str


@dataclass(frozen=True)
class Expired:
    order_id: uuid.UUID


@dataclass(frozen=True)
class Refunded:
    payment_ref: str
    refund_ref: str
    amount_cents: int


@dataclass(frozen=True)
class RefundFailed:
    payment_ref: str
    reason: str


type PaymentEvent = Paid | Expired | Refunded | RefundFailed


class PaymentProvider(Protocol):
    name: str

    async def create_checkout(self, order: Order) -> Checkout:
        """Create a page where the buyer pays. The same order always gives the same page."""

    async def check(self, checkout_ref: str) -> PaymentEvent | None:
        """Ask what happened to a checkout, in case the webhook never arrived."""

    async def refund(self, payment_ref: str, amount_cents: int, key: str) -> PaymentEvent | None:
        """Give the money back, once for each key. None means that it takes a while."""

    async def check_refund(self, payment_ref: str) -> PaymentEvent | None: ...

    def read_webhook(self, headers: Mapping[str, str], body: bytes) -> PaymentEvent | None:
        """Check who sent this, and translate it. None means that it does not concern us."""


def order_id(value: object) -> uuid.UUID | None:
    """Our id in data from the provider. The same account may have payments from elsewhere."""
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None
