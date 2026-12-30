"""Stripe Checkout. https://docs.stripe.com/api/checkout/sessions"""

import hashlib
import hmac
import json
import time
from collections.abc import Mapping
from typing import Any

import httpx

from app.providers.payments.base import (
    Checkout,
    Expired,
    InvalidWebhook,
    Order,
    Paid,
    PaymentEvent,
    Refunded,
    RefundFailed,
    order_id,
)
from app.providers.payments.http import call

API_VERSION = "2026-12-16.endive"
TOLERANCE_SECONDS = 300


class Stripe:
    name = "stripe"

    def __init__(
        self,
        secret_key: str,
        webhook_secret: str,
        url: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._webhook_secret = webhook_secret.encode()
        self._client = httpx.AsyncClient(
            base_url=f"{url}/v1",
            auth=(secret_key, ""),
            headers={"Stripe-Version": API_VERSION},
            timeout=20,
            transport=transport,
        )

    async def create_checkout(self, order: Order) -> Checkout:
        line = "line_items[0]"
        form = {
            "mode": "payment",
            "client_reference_id": str(order.id),
            "customer_email": order.email,
            "success_url": order.return_url,
            "cancel_url": order.return_url,
            "expires_at": int(order.expires_at.timestamp()),
            # We compare the amount with the price, so nothing may convert it.
            "adaptive_pricing[enabled]": "false",
            f"{line}[quantity]": 1,
            f"{line}[price_data][currency]": order.currency,
            f"{line}[price_data][unit_amount]": order.amount_cents,
            f"{line}[price_data][product_data][name]": order.title,
        }
        headers = {"Idempotency-Key": f"checkout-{order.id}"}
        session = await call(self._client, "POST", "/checkout/sessions", data=form, headers=headers)
        return Checkout(ref=session["id"], url=session["url"])

    async def check(self, checkout_ref: str) -> PaymentEvent | None:
        return _session(await call(self._client, "GET", f"/checkout/sessions/{checkout_ref}"))

    async def refund(self, payment_ref: str, amount_cents: int, key: str) -> PaymentEvent | None:
        form = {"payment_intent": payment_ref, "amount": amount_cents}
        headers = {"Idempotency-Key": f"refund-{key}"}
        return _refund(await call(self._client, "POST", "/refunds", data=form, headers=headers))

    async def check_refund(self, payment_ref: str) -> PaymentEvent | None:
        found = await call(self._client, "GET", "/refunds", params={"payment_intent": payment_ref})
        return _refund(found["data"][0]) if found["data"] else None

    def read_webhook(self, headers: Mapping[str, str], body: bytes) -> PaymentEvent | None:
        self._check_signature(headers.get("stripe-signature", ""), body)
        event = json.loads(body)
        found = event["data"]["object"]
        match event["type"]:
            case (
                "checkout.session.completed"
                | "checkout.session.async_payment_succeeded"
                | "checkout.session.expired"
            ):
                return _session(found)
            case "checkout.session.async_payment_failed":  # a bank transfer, days later
                order = order_id(found.get("client_reference_id"))
                return Expired(order) if order else None
            case "refund.created" | "refund.updated" | "refund.failed":
                return _refund(found)
        return None

    def _check_signature(self, header: str, body: bytes) -> None:
        parts = [part.strip().partition("=") for part in header.split(",")]
        sent_at = next((value for name, _, value in parts if name == "t"), "")
        signed = f"{sent_at}.".encode() + body
        expected = hmac.new(self._webhook_secret, signed, hashlib.sha256).hexdigest()
        # There can be several, while a secret is being replaced.
        signatures = [value for name, _, value in parts if name == "v1"]
        if not any(hmac.compare_digest(expected, s) for s in signatures if s.isascii()):
            raise InvalidWebhook("wrong signature")
        # Otherwise, someone who recorded a message could send it again much later.
        if abs(time.time() - int(sent_at)) > TOLERANCE_SECONDS:
            raise InvalidWebhook("too old")


def _session(session: dict[str, Any]) -> PaymentEvent | None:
    order = order_id(session.get("client_reference_id"))
    if order is None:
        return None
    # `complete` is not enough: with some methods, the money arrives days later.
    if session["payment_status"] == "paid":
        return Paid(
            order_id=order,
            payment_ref=session["payment_intent"],
            amount_cents=session["amount_total"],
            currency=session["currency"],
        )
    return Expired(order) if session["status"] == "expired" else None


def _refund(refund: dict[str, Any]) -> PaymentEvent | None:
    payment = refund.get("payment_intent")
    if not payment:
        return None
    if refund["status"] == "succeeded":
        return Refunded(payment, refund["id"], refund["amount"])
    if refund["status"] in ("failed", "canceled"):
        return RefundFailed(payment, refund.get("failure_reason") or refund["status"])
    return None
