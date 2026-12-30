"""Razorpay Payment Links. https://razorpay.com/docs/api/payments/payment-links/"""

import hashlib
import hmac
import json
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
    ProviderRefused,
    Refunded,
    RefundFailed,
    order_id,
)
from app.providers.payments.http import call


class Razorpay:
    name = "razorpay"

    def __init__(
        self,
        key_id: str,
        key_secret: str,
        webhook_secret: str,
        url: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._webhook_secret = webhook_secret.encode()
        self._client = httpx.AsyncClient(
            base_url=f"{url}/v1", auth=(key_id, key_secret), timeout=20, transport=transport
        )

    async def create_checkout(self, order: Order) -> Checkout:
        body = {
            "amount": order.amount_cents,
            "currency": order.currency.upper(),
            "reference_id": str(order.id),
            "description": order.title,
            "customer": {"email": order.email},
            "notify": {"sms": False, "email": False},
            "reminder_enable": False,
            "expire_by": int(order.expires_at.timestamp()),
            "callback_url": order.return_url,
            "callback_method": "get",
        }
        try:
            link = await call(self._client, "POST", "/payment_links/", json=body)
        except ProviderRefused:
            # Links have no idempotency key. But a reference can be used only once, so if our
            # first request did work, this finds what it created.
            found = await call(
                self._client, "GET", "/payment_links/", params={"reference_id": str(order.id)}
            )
            if not found.get("payment_links"):
                raise
            link = found["payment_links"][0]
        return Checkout(ref=link["id"], url=link["short_url"])

    async def check(self, checkout_ref: str) -> PaymentEvent | None:
        link = await call(self._client, "GET", f"/payment_links/{checkout_ref}")
        payments = link.get("payments") or [{}]
        return _link(link, payments[0].get("payment_id"))

    async def refund(self, payment_ref: str, amount_cents: int, key: str) -> PaymentEvent | None:
        return _refund(
            await call(
                self._client,
                "POST",
                f"/payments/{payment_ref}/refund",
                json={"amount": amount_cents, "speed": "normal"},
                headers={"X-Refund-Idempotency": key},
            )
        )

    async def check_refund(self, payment_ref: str) -> PaymentEvent | None:
        found = await call(self._client, "GET", f"/payments/{payment_ref}/refunds")
        return _refund(found["items"][0]) if found["items"] else None

    def read_webhook(self, headers: Mapping[str, str], body: bytes) -> PaymentEvent | None:
        expected = hmac.new(self._webhook_secret, body, hashlib.sha256).hexdigest()
        signature = headers.get("x-razorpay-signature", "")
        if not signature.isascii() or not hmac.compare_digest(expected, signature):
            raise InvalidWebhook("wrong signature")
        event = json.loads(body)
        payload = event["payload"]
        match event["event"]:
            case "payment_link.paid":
                payment = payload["payment"]["entity"]["id"]
                return _link(payload["payment_link"]["entity"], payment)
            case "payment_link.expired" | "payment_link.cancelled":
                return _link(payload["payment_link"]["entity"], None)
            case "refund.processed" | "refund.failed":
                return _refund(payload["refund"]["entity"])
        return None


def _link(link: dict[str, Any], payment_ref: str | None) -> PaymentEvent | None:
    order = order_id(link.get("reference_id"))
    if order is None:
        return None
    if link["status"] == "paid" and payment_ref:
        return Paid(order, payment_ref, link["amount_paid"], link["currency"].lower())
    return Expired(order) if link["status"] in ("expired", "cancelled") else None


def _refund(refund: dict[str, Any]) -> PaymentEvent | None:
    if refund["status"] == "processed":
        return Refunded(refund["payment_id"], refund["id"], refund["amount"])
    if refund["status"] == "failed":
        return RefundFailed(refund["payment_id"], "failed")
    return None
