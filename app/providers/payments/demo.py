"""A pretend payment company, so that you can try everything without an account.

It keeps payments in Redis. `app/demo.py` contains its payment page.
"""

import hashlib
import hmac
import json
from collections.abc import Mapping
from typing import Any

from app.providers.payments.base import (
    Checkout,
    Expired,
    InvalidWebhook,
    Order,
    Paid,
    PaymentEvent,
    ProviderRefused,
    Refunded,
    order_id,
)
from app.redis_client import redis

DAY = 86400


class Demo:
    name = "demo"

    def __init__(self, secret: str, public_url: str) -> None:
        self._secret = secret.encode()
        self._public_url = public_url

    async def create_checkout(self, order: Order) -> Checkout:
        ref = f"demo_{order.id.hex}"
        payment = {
            "order_id": str(order.id),
            "title": order.title,
            "amount": order.amount_cents,
            "currency": order.currency,
            "return_url": order.return_url,
            "status": "open",
        }
        await redis.set(f"demo:{ref}", json.dumps(payment), ex=30 * DAY, nx=True)
        return Checkout(ref=ref, url=f"{self._public_url}/demo/{ref}")

    async def find(self, ref: str) -> dict[str, Any] | None:
        found = await redis.get(f"demo:{ref}")
        return json.loads(found) if found else None

    async def change(self, ref: str, status: str) -> tuple[dict[str, str], bytes]:
        """Change the status, and return the webhook that a real company would send."""
        payment = await self.find(ref)
        if payment is None:
            raise ProviderRefused("unknown payment")
        payment["status"] = status
        await redis.set(f"demo:{ref}", json.dumps(payment), keepttl=True)
        body = json.dumps({"ref": ref, **payment}).encode()
        return {"x-demo-signature": self._sign(body)}, body

    async def check(self, checkout_ref: str) -> PaymentEvent | None:
        payment = await self.find(checkout_ref)
        return _event({"ref": checkout_ref, **payment}) if payment else None

    async def refund(self, payment_ref: str, amount_cents: int, key: str) -> PaymentEvent | None:
        await self.change(payment_ref, "refunded")
        return await self.check(payment_ref)

    async def check_refund(self, payment_ref: str) -> PaymentEvent | None:
        event = await self.check(payment_ref)
        return event if isinstance(event, Refunded) else None

    def read_webhook(self, headers: Mapping[str, str], body: bytes) -> PaymentEvent | None:
        signature = headers.get("x-demo-signature", "")
        if not signature.isascii() or not hmac.compare_digest(signature, self._sign(body)):
            raise InvalidWebhook("wrong signature")
        return _event(json.loads(body))

    def _sign(self, body: bytes) -> str:
        return hmac.new(self._secret, b"demo-webhook:" + body, hashlib.sha256).hexdigest()


def _event(payment: dict[str, Any]) -> PaymentEvent | None:
    order = order_id(payment["order_id"])
    match payment["status"]:
        case "paid" if order:
            return Paid(order, payment["ref"], payment["amount"], payment["currency"])
        case "expired" if order:
            return Expired(order)
        case "refunded":
            return Refunded(payment["ref"], f"{payment['ref']}_refund", payment["amount"])
    return None
