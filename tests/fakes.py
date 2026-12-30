"""Pretend payment companies. They answer like the real ones, as far as we use them.

`docker/test/stripe.py` runs the first one as a server. `test_providers.py` also sends our
requests to the official mock server of Stripe, so this one cannot drift away from their API.
"""

import base64
import hashlib
import hmac
import json
import time
import uuid
from urllib.parse import parse_qsl

import httpx

from app.providers.payments.demo import Demo
from app.providers.payments.razorpay import Razorpay
from app.providers.payments.stripe import Stripe


def sign(secret, body):
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


class Company:
    """What the tests can do with every payment company."""

    def __init__(self):
        self.trouble = []  # answers to give instead, before working again
        self.lose_answers = False  # do the work, but never answer
        self.refunds = {}

    async def handle(self, request):
        if self.trouble:
            trouble = self.trouble.pop(0)
            if isinstance(trouble, Exception):
                raise trouble
            return httpx.Response(trouble, json={"error": {"message": "no", "description": "no"}})
        user, _, password = (
            base64.b64decode(request.headers["authorization"].split()[1]).decode().partition(":")
        )
        assert (user, password) == self.login
        response = self.answer(request)
        if self.lose_answers:
            raise httpx.ReadTimeout("lost")
        return response


class FakeStripe(Company):
    login = ("sk_test_1", "")
    webhook_secret = "whsec_1"

    def __init__(self):
        super().__init__()
        self.sessions = {}
        self.answers = {}
        self.refund_status = "succeeded"
        self.provider = Stripe(
            self.login[0], self.webhook_secret, "http://stripe", httpx.MockTransport(self.handle)
        )

    def answer(self, request):
        path = request.url.path.removeprefix("/v1")
        if request.method == "GET":
            if path == "/refunds":
                payment = request.url.params["payment_intent"]
                found = [r for r in self.refunds.values() if r["payment_intent"] == payment]
                return httpx.Response(200, json={"data": found[::-1]})
            return httpx.Response(200, json=self.sessions[path.rpartition("/")[2]])
        form = dict(parse_qsl(request.content.decode(), strict_parsing=True))
        key = request.headers["idempotency-key"]
        if key in self.answers:
            before, answer = self.answers[key]
            if before != form:
                return httpx.Response(400, json={"error": {"message": "other parameters"}})
            return httpx.Response(200, json=answer)
        answer = self.create_refund(form) if path == "/refunds" else self.create_session(form)
        if "error" in answer:
            return httpx.Response(400, json=answer)
        self.answers[key] = form, answer
        return httpx.Response(200, json=answer)

    def create_session(self, form):
        if not 30 * 60 <= int(form["expires_at"]) - time.time() <= 24 * 3600:
            return {"error": {"message": "expires_at must be between 30 minutes and 24 hours"}}
        ref = f"cs_{uuid.uuid4().hex}"
        self.sessions[ref] = {
            "id": ref,
            "url": f"https://checkout.stripe.test/{ref}",
            "status": "open",
            "payment_status": "unpaid",
            "payment_intent": None,
            "client_reference_id": form["client_reference_id"],
            "amount_total": int(form["line_items[0][price_data][unit_amount]"]),
            "currency": form["line_items[0][price_data][currency]"],
        }
        return self.sessions[ref]

    def create_refund(self, form):
        payment = form["payment_intent"]
        if any(
            r["payment_intent"] == payment and r["status"] != "failed"
            for r in self.refunds.values()
        ):
            return {"error": {"message": "Charge has already been refunded."}}
        ref = f"re_{uuid.uuid4().hex}"
        self.refunds[ref] = {
            "id": ref,
            "payment_intent": payment,
            "amount": int(form["amount"]),
            "status": self.refund_status,
        }
        return self.refunds[ref]

    def webhook(self, kind, thing, sent_at=None):
        body = json.dumps({"type": kind, "data": {"object": thing}}).encode()
        sent_at = int(sent_at or time.time())
        signature = sign(self.webhook_secret, f"{sent_at}.".encode() + body)
        return {"stripe-signature": f"t={sent_at},v1={signature}"}, body

    async def pay(self, ref, amount=None):
        session = self.sessions[ref]
        session.update(status="complete", payment_status="paid", payment_intent=f"pi_{ref}")
        session["amount_total"] = amount or session["amount_total"]
        return self.webhook("checkout.session.completed", session)

    async def expire(self, ref):
        self.sessions[ref]["status"] = "expired"
        return self.webhook("checkout.session.expired", self.sessions[ref])

    async def finish_refund(self, payment_ref, status="succeeded", amount=None):
        refund = next(r for r in self.refunds.values() if r["payment_intent"] == payment_ref)
        refund.update(status=status, amount=amount or refund["amount"])
        kind = "refund.failed" if status == "failed" else "refund.updated"
        return self.webhook(kind, refund)


class FakeRazorpay(Company):
    login = ("rzp_test_1", "secret")
    webhook_secret = "razorpay-webhook"

    def __init__(self):
        super().__init__()
        self.links = {}
        self.keys = {}
        self.refund_status = "processed"
        self.provider = Razorpay(
            *self.login, self.webhook_secret, "http://razorpay", httpx.MockTransport(self.handle)
        )

    def answer(self, request):
        path = request.url.path.removeprefix("/v1")
        if path == "/payment_links/":
            if request.method == "GET":
                wanted = request.url.params["reference_id"]
                found = [x for x in self.links.values() if x["reference_id"] == wanted]
                return httpx.Response(200, json={"payment_links": found})
            return self.create_link(json.loads(request.content))
        if path.startswith("/payment_links/"):
            return httpx.Response(200, json=self.links[path.rpartition("/")[2]])
        payment = path.split("/")[2]
        if request.method == "GET":
            found = [r for r in self.refunds.values() if r["payment_id"] == payment]
            return httpx.Response(200, json={"items": found[::-1]})
        return self.create_refund(payment, request)

    def create_link(self, body):
        known = {
            *("amount", "currency", "reference_id", "description", "customer", "notify"),
            *("reminder_enable", "expire_by", "callback_url", "callback_method"),
        }
        assert set(body) <= known
        assert len(body["reference_id"]) <= 40
        if any(x["reference_id"] == body["reference_id"] for x in self.links.values()):
            text = "payment link creation with reference ID already attempted"
            return httpx.Response(400, json={"error": {"description": text}})
        ref = f"plink_{uuid.uuid4().hex[:14]}"
        self.links[ref] = {
            "id": ref,
            "short_url": f"https://rzp.test/{ref}",
            "status": "created",
            "reference_id": body["reference_id"],
            "amount": body["amount"],
            "amount_paid": 0,
            "currency": body["currency"],
            "payments": None,
        }
        return httpx.Response(200, json=self.links[ref])

    def create_refund(self, payment, request):
        key = request.headers["x-refund-idempotency"]
        assert len(key) >= 10
        if key in self.keys:
            return httpx.Response(200, json=self.keys[key])
        if any(
            r["payment_id"] == payment and r["status"] != "failed" for r in self.refunds.values()
        ):
            text = "The payment has been fully refunded already"
            return httpx.Response(400, json={"error": {"description": text}})
        ref = f"rfnd_{uuid.uuid4().hex[:14]}"
        amount = json.loads(request.content)["amount"]
        self.refunds[ref] = {
            "id": ref,
            "payment_id": payment,
            "amount": amount,
            "currency": "INR",
            "status": self.refund_status,
        }
        self.keys[key] = self.refunds[ref]
        return httpx.Response(200, json=self.refunds[ref])

    def webhook(self, kind, **things):
        payload = {name: {"entity": thing} for name, thing in things.items()}
        body = json.dumps({"event": kind, "payload": payload}).encode()
        return {"x-razorpay-signature": sign(self.webhook_secret, body)}, body

    async def pay(self, ref, amount=None):
        link = self.links[ref]
        payment = f"pay_{ref}"
        link.update(status="paid", amount_paid=amount or link["amount"])
        link["payments"] = [{"payment_id": payment}]
        return self.webhook("payment_link.paid", payment_link=link, payment={"id": payment})

    async def expire(self, ref):
        self.links[ref]["status"] = "expired"
        return self.webhook("payment_link.expired", payment_link=self.links[ref])

    async def finish_refund(self, payment_ref, status="processed", amount=None):
        refund = next(r for r in self.refunds.values() if r["payment_id"] == payment_ref)
        status = {"succeeded": "processed"}.get(status, status)
        refund.update(status=status, amount=amount or refund["amount"])
        return self.webhook(f"refund.{status}", refund=refund)


class FakeDemo(Company):
    """The demo provider is its own company."""

    def __init__(self):
        super().__init__()
        self.provider = Demo("a secret", "http://test")

    async def pay(self, ref, amount=None):
        return await self.provider.change(ref, "paid")

    async def expire(self, ref):
        return await self.provider.change(ref, "expired")

    async def finish_refund(self, payment_ref, status="succeeded", amount=None):
        return await self.provider.change(payment_ref, "refunded")
