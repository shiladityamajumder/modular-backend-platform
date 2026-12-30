"""Selling a file, from the payment page to the download, and back again for a refund.

No transaction stays open while we wait for a payment provider. Purchases are saved before the
provider hears of them, so if this process dies at any point, the purchase is still there to be
continued with the same idempotency key.
"""

import asyncio
import hashlib
import hmac
import uuid
from collections.abc import Mapping, Sequence
from datetime import timedelta

import structlog
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import providers
from app.config import get_settings
from app.db import SessionLocal, now
from app.errors import Problem, not_found
from app.jobs import enqueue
from app.modules.catalog.service import download_url, find_published
from app.modules.purchases import books
from app.modules.purchases.models import Purchase
from app.observability import PAYMENT_EVENTS, PURCHASES_TO_REVIEW
from app.providers.payments.base import (
    Expired,
    InvalidWebhook,
    Order,
    Paid,
    PaymentEvent,
    ProviderRefused,
    ProviderUnavailable,
    Refunded,
    RefundFailed,
)

logger = structlog.get_logger(__name__)

TIME_TO_PAY = timedelta(hours=2)


# --- Buying ---------------------------------------------------------------------


async def buy(product_id: uuid.UUID, email: str, key: str) -> Purchase:
    """Create a purchase and its payment page. The same key always gives the same purchase."""
    purchase = await _save(product_id, email, key)
    if purchase.checkout_url or purchase.status != "pending":
        return purchase
    provider = providers.payment_providers()[purchase.provider]
    order = Order(
        id=purchase.id,
        title=purchase.title,
        amount_cents=purchase.amount_cents,
        currency=purchase.currency,
        email=purchase.email,
        expires_at=purchase.expires_at,
        return_url=f"{get_settings().public_url}/?purchase={purchase.id}",
    )
    try:
        checkout = await provider.create_checkout(order)
    except ProviderUnavailable as error:
        logger.warning("checkout_unavailable", provider=provider.name, reason=str(error))
        raise Problem(
            503,
            "payment_unavailable",
            "The payment page is not available. Try again in a moment.",
            **{"Retry-After": "5"},
        ) from error
    except ProviderRefused as error:
        logger.exception("checkout_refused", provider=provider.name, purchase_id=str(purchase.id))
        raise Problem(502, "payment_refused", "This cannot be paid at the moment.") from error
    async with SessionLocal.begin() as db:
        saved = await db.get_one(Purchase, purchase.id, with_for_update=True)
        saved.checkout_ref = checkout.ref
        saved.checkout_url = checkout.url
    return saved


async def _save(product_id: uuid.UUID, email: str, key: str) -> Purchase:
    settings = get_settings()
    async with SessionLocal.begin() as db:
        product = await find_published(db, product_id)
        new = {
            "product_id": product.id,
            "seller_id": product.seller_id,
            "email": email,
            "title": product.title,
            "amount_cents": product.price_cents,
            "fee_cents": product.price_cents * settings.fee_percent // 100,
            "currency": product.currency,
            "idempotency_key": key,
            "expires_at": now() + TIME_TO_PAY,
            "provider": settings.payment_provider,
        }
        await db.execute(
            insert(Purchase)
            .values(new)
            .on_conflict_do_nothing(index_elements=[Purchase.idempotency_key])
        )
        purchase = (await db.scalars(select(Purchase).where(Purchase.idempotency_key == key))).one()
    if (purchase.product_id, purchase.email) != (product_id, email):
        raise Problem(409, "key_reused", "This Idempotency-Key belongs to another purchase.")
    return purchase


# --- What the payment provider tells us -----------------------------------------


async def receive_webhook(name: str, headers: Mapping[str, str], body: bytes) -> None:
    provider = providers.payment_providers().get(name)
    if provider is None:
        raise not_found("Provider")
    try:
        event = provider.read_webhook(headers, body)
    except InvalidWebhook as error:
        raise Problem(400, "invalid_signature", "The signature is not valid.") from error
    if event:
        await apply(name, event, source="webhook")


async def apply(provider: str, event: PaymentEvent, source: str) -> None:
    """Change a purchase after something happened to its payment.

    Events arrive several times, late, in any order, and from more than one source. The lock
    puts them in line, and each one only acts if the purchase is in a state that it can change.
    """
    async with SessionLocal.begin() as db:
        if isinstance(event, Paid | Expired):
            which = Purchase.id == event.order_id
        else:
            which = Purchase.payment_ref == event.payment_ref
        purchase = await db.scalar(
            select(Purchase).where(which, Purchase.provider == provider).with_for_update()
        )
        if purchase is None:  # the account at the provider may be used for other things too
            logger.info("payment_not_ours", provider=provider)
            return
        before = purchase.status
        match event:
            case Paid():
                await _paid(db, purchase, event)
            case Expired() if purchase.status == "pending":
                purchase.status = "expired"
            case Refunded():
                await _refunded(db, purchase, event)
            case RefundFailed():
                _refund_failed(purchase, event)
        changed = purchase.status != before
    if changed:
        PAYMENT_EVENTS.labels(provider, type(event).__name__.lower(), source).inc()
        logger.info(
            "purchase_changed",
            purchase_id=str(purchase.id),
            before=before,
            after=purchase.status,
            source=source,
        )


async def _paid(db: AsyncSession, purchase: Purchase, event: Paid) -> None:
    # Also after it expired: the money is here, so the buyer gets the file.
    if purchase.status not in ("pending", "expired"):
        return
    purchase.payment_ref = event.payment_ref
    if (event.amount_cents, event.currency) != (purchase.amount_cents, purchase.currency):
        purchase.status = "review"
        _needs_person(purchase, "wrong_amount")
        return
    purchase.status = "paid"
    await books.sale(db, purchase)
    enqueue(db, "send_file", purchase_id=str(purchase.id))


async def _refunded(db: AsyncSession, purchase: Purchase, event: Refunded) -> None:
    """Also for refunds that somebody made on the website of the provider."""
    if purchase.status not in ("paid", "refunding"):
        return
    if event.amount_cents != purchase.amount_cents:
        _needs_person(purchase, "partial_refund")
        return
    purchase.status = "refunded"
    purchase.problem = None
    await books.refund(db, purchase)
    enqueue(db, "send_refund_notice", purchase_id=str(purchase.id))


def _refund_failed(purchase: Purchase, event: RefundFailed) -> None:
    if purchase.status == "refunding":
        purchase.status = "paid"
        purchase.problem = f"refund_failed: {event.reason}"[:200]
    elif purchase.status == "refunded" and not purchase.problem:
        # The bank sent the money back days later. The provider has it again.
        _needs_person(purchase, "refund_returned")


def _needs_person(purchase: Purchase, problem: str) -> None:
    if purchase.problem != problem:
        purchase.problem = problem
        PURCHASES_TO_REVIEW.labels(problem).inc()
        logger.error("purchase_needs_review", purchase_id=str(purchase.id), problem=problem)


# --- Asking, in case nobody told us ---------------------------------------------


async def check_open() -> None:
    """Ask the providers about purchases that have waited for news for too long.

    A webhook can get lost, and then somebody has paid and receives nothing. The older a
    purchase is, the less often we ask.
    """
    while purchases := await _claim_open():
        await asyncio.gather(*(_check(purchase) for purchase in purchases))


async def _claim_open() -> Sequence[Purchase]:
    after = timedelta(seconds=get_settings().check_after_seconds)
    age = func.extract("epoch", func.now() - Purchase.created_at)
    waited = func.extract("epoch", func.now() - Purchase.checked_at)
    due = (
        select(Purchase.id)
        .where(
            Purchase.status.in_(("pending", "refunding")),
            Purchase.checked_at < now() - after,
            waited > age / 10,
        )
        .order_by(Purchase.checked_at)
        .limit(5)
        .with_for_update(skip_locked=True)
    )
    async with SessionLocal.begin() as db:
        claimed = await db.scalars(
            update(Purchase)
            .where(Purchase.id.in_(due.scalar_subquery()))
            .values(checked_at=now())
            .returning(Purchase)
        )
        return claimed.all()


async def _check(purchase: Purchase) -> None:
    try:
        event = await _ask(purchase)
    except (ProviderUnavailable, ProviderRefused) as error:
        logger.warning("check_failed", purchase_id=str(purchase.id), reason=str(error))
        return
    if event:
        await apply(purchase.provider, event, source="check")


async def _ask(purchase: Purchase) -> PaymentEvent | None:
    if purchase.status == "pending" and not purchase.checkout_ref:
        # The buyer never got an address to pay at.
        return Expired(purchase.id) if purchase.expires_at < now() else None
    provider = providers.payment_providers().get(purchase.provider)
    if provider is None:
        raise ProviderUnavailable(f"no keys for {purchase.provider}")
    if purchase.status == "refunding":
        return await provider.check_refund(purchase.payment_ref or "")
    return await provider.check(purchase.checkout_ref or "")


# --- Refunds --------------------------------------------------------------------


async def find_sale(db: AsyncSession, seller_id: uuid.UUID, purchase_id: uuid.UUID) -> Purchase:
    """Find and lock a purchase from this seller."""
    purchase = await db.scalar(
        select(Purchase)
        .where(Purchase.id == purchase_id, Purchase.seller_id == seller_id)
        .with_for_update()
    )
    if purchase is None:
        raise not_found("Sale")
    return purchase


def request_refund(db: AsyncSession, purchase: Purchase) -> None:
    if purchase.status in ("refunding", "refunded"):
        return
    if purchase.status != "paid":
        raise Problem(409, "not_paid", "Only a paid purchase can be refunded.")
    purchase.status = "refunding"
    purchase.problem = None
    purchase.checked_at = now()
    # Providers repeat their first answer for the same key, also if it was a failure. So a new
    # request needs a new key, while the attempts of one job must share theirs.
    purchase.refund_attempt += 1
    enqueue(db, "refund", purchase_id=str(purchase.id))


async def refund(purchase_id: uuid.UUID) -> None:
    """Give the money back. If the answer gets lost, the job runs again with the same key."""
    async with SessionLocal() as db:
        purchase = await db.get_one(Purchase, purchase_id)
    if purchase.status != "refunding" or not purchase.payment_ref:
        return
    provider = providers.payment_providers().get(purchase.provider)
    if provider is None:
        raise ProviderUnavailable(f"no keys for {purchase.provider}")
    key = f"{purchase.id}-{purchase.refund_attempt}"
    event: PaymentEvent | None
    try:
        event = await provider.refund(purchase.payment_ref, purchase.amount_cents, key)
    except ProviderRefused as error:
        # Perhaps somebody was faster, on the website of the provider.
        event = await provider.check_refund(purchase.payment_ref)
        if not isinstance(event, Refunded):
            event = RefundFailed(purchase.payment_ref, str(error))
    if event:
        await apply(purchase.provider, event, source="refund")


# --- Downloads ------------------------------------------------------------------


def _signature(purchase_id: uuid.UUID) -> str:
    secret = get_settings().secret_key.get_secret_value().encode()
    return hmac.new(secret, b"download:" + purchase_id.bytes, hashlib.sha256).hexdigest()


def download_link(purchase_id: uuid.UUID) -> str:
    """The link for the buyer. It is calculated, so no list of valid links can be stolen."""
    url = get_settings().public_url
    return f"{url}/api/v1/downloads/{purchase_id}/{_signature(purchase_id)}"


async def open_download(db: AsyncSession, purchase_id: uuid.UUID, signature: str) -> str:
    if not hmac.compare_digest(signature.encode(), _signature(purchase_id).encode()):
        raise not_found("Download")
    purchase = await db.get(Purchase, purchase_id)
    if purchase is None or purchase.status not in ("paid", "refunding"):
        raise Problem(410, "not_paid", "This purchase is not paid, or it was refunded.")
    return await download_url(db, purchase.product_id)
