"""Contracts: every provider of one kind has to pass the same tests.

That is what makes them exchangeable. To add a provider, add it to the lists here.
"""

import json
import os
import time
import uuid
from datetime import timedelta
from types import SimpleNamespace

import boto3
import httpx
import pytest
from botocore.config import Config

from app import providers
from app.db import now
from app.providers.email.base import Message
from app.providers.email.sendgrid import SendGrid
from app.providers.email.smtp import Smtp
from app.providers.payments.base import (
    Expired,
    InvalidWebhook,
    Order,
    Paid,
    ProviderRefused,
    ProviderUnavailable,
    Refunded,
    RefundFailed,
)
from app.providers.payments.stripe import Stripe
from app.providers.storage.s3 import S3
from tests.fakes import FakeDemo, FakeRazorpay, FakeStripe


def server(name):
    """The address of a server that these tests need. CI always has it."""
    url = os.environ.get(name)
    if not url and os.environ.get("CI"):
        pytest.fail(f"{name} is not set")
    return url or pytest.skip(f"{name} is not set")


def new_order(**changes):
    values = {
        "id": uuid.uuid4(),
        "title": "Tea & Ünicode = 100%",
        "amount_cents": 1999,
        "currency": "usd",
        "email": "buyer@example.com",
        "expires_at": now() + timedelta(hours=2),
        "return_url": "https://shop.test/?purchase=1",
    }
    return Order(**values | changes)


# --- Payments -------------------------------------------------------------------


@pytest.fixture(params=[FakeDemo, FakeStripe, FakeRazorpay], ids=["demo", "stripe", "razorpay"])
def company(request):
    return request.param()


@pytest.fixture(params=[FakeStripe, FakeRazorpay], ids=["stripe", "razorpay"])
def remote(request):
    """Companies that we reach over the network."""
    return request.param()


async def test_the_same_order_gives_the_same_checkout(company):
    order = new_order()
    first = await company.provider.create_checkout(order)
    assert await company.provider.create_checkout(order) == first
    other = await company.provider.create_checkout(new_order())
    assert other.ref != first.ref
    assert first.url.startswith("http")


async def test_a_lost_answer_does_not_create_a_second_checkout(remote):
    order = new_order()
    remote.lose_answers = True
    with pytest.raises(ProviderUnavailable):
        await remote.provider.create_checkout(order)
    remote.lose_answers = False
    checkout = await remote.provider.create_checkout(order)
    created = remote.sessions if isinstance(remote, FakeStripe) else remote.links
    assert list(created) == [checkout.ref]


async def test_paying(company):
    order = new_order()
    checkout = await company.provider.create_checkout(order)
    assert await company.provider.check(checkout.ref) is None
    webhook = await company.pay(checkout.ref)
    event = company.provider.read_webhook(*webhook)
    assert isinstance(event, Paid)
    assert (event.order_id, event.amount_cents, event.currency) == (order.id, 1999, "usd")
    assert event.payment_ref
    assert await company.provider.check(checkout.ref) == event


async def test_expiring(company):
    order = new_order()
    checkout = await company.provider.create_checkout(order)
    webhook = await company.expire(checkout.ref)
    assert company.provider.read_webhook(*webhook) == Expired(order.id)
    assert await company.provider.check(checkout.ref) == Expired(order.id)


async def paid(company):
    checkout = await company.provider.create_checkout(new_order())
    return company.provider.read_webhook(*await company.pay(checkout.ref)).payment_ref


async def test_refunding(company):
    payment = await paid(company)
    assert await company.provider.check_refund(payment) is None
    event = await company.provider.refund(payment, 1999, "a-long-key-1")
    assert isinstance(event, Refunded)
    assert (event.payment_ref, event.amount_cents) == (payment, 1999)
    assert await company.provider.refund(payment, 1999, "a-long-key-1") == event
    assert await company.provider.check_refund(payment) == event
    assert company.provider.read_webhook(*await company.finish_refund(payment)) == event


async def test_a_lost_answer_does_not_refund_twice(remote):
    payment = await paid(remote)
    remote.lose_answers = True
    with pytest.raises(ProviderUnavailable):
        await remote.provider.refund(payment, 1999, "a-long-key-1")
    remote.lose_answers = False
    assert isinstance(await remote.provider.refund(payment, 1999, "a-long-key-1"), Refunded)
    assert len(remote.refunds) == 1
    with pytest.raises(ProviderRefused, match="refunded"):
        await remote.provider.refund(payment, 1999, "a-long-key-2")


async def test_a_refund_that_takes_a_while(remote):
    payment = await paid(remote)
    remote.refund_status = "pending"
    assert await remote.provider.refund(payment, 1999, "a-long-key-1") is None
    assert await remote.provider.check_refund(payment) is None
    webhook = await remote.finish_refund(payment, status="failed")
    event = remote.provider.read_webhook(*webhook)
    assert event == await remote.provider.check_refund(payment)
    assert event == RefundFailed(payment, "failed")


@pytest.mark.parametrize("forge", ["body", "signature", "none", "strange"])
async def test_forged_webhooks_are_refused(company, forge):
    checkout = await company.provider.create_checkout(new_order())
    headers, body = await company.pay(checkout.ref)
    ((name, signature),) = headers.items()
    if forge == "body":
        body = body.replace(b"1999", b"1998")
    else:
        headers = {
            "signature": {name: signature[:-1] + ("0" if signature[-1] != "0" else "1")},
            "none": {},
            "strange": {name: "t=é,v1=é,,="},
        }[forge]
    with pytest.raises(InvalidWebhook):
        company.provider.read_webhook(headers, body)


@pytest.mark.parametrize("trouble", [500, 503, 429, 409, 401, httpx.ConnectTimeout("slow")])
async def test_trouble_is_worth_another_try(remote, trouble):
    remote.trouble = [trouble]
    with pytest.raises(ProviderUnavailable):
        await remote.provider.create_checkout(new_order())
    assert await remote.provider.create_checkout(new_order())


async def test_a_refusal_is_final(remote):
    payment = await paid(remote)
    remote.trouble = [400]
    with pytest.raises(ProviderRefused, match="no"):
        await remote.provider.refund(payment, 1999, "a-long-key-1")


async def test_payments_from_elsewhere_are_ignored(remote):
    """The same account can also sell other things."""
    checkout = await remote.provider.create_checkout(new_order(id="something else"))
    assert remote.provider.read_webhook(*await remote.pay(checkout.ref)) is None
    other = remote.webhook("customer.created", {}) if isinstance(remote, FakeStripe) else None
    other = other or remote.webhook("order.paid", order={})
    assert remote.provider.read_webhook(*other) is None


async def test_stripe_signatures():
    stripe = FakeStripe()
    checkout = await stripe.provider.create_checkout(new_order())
    await stripe.pay(checkout.ref)
    session = stripe.sessions[checkout.ref]
    kind = "checkout.session.completed"
    with pytest.raises(InvalidWebhook, match="old"):  # recorded, and sent again later
        stripe.provider.read_webhook(*stripe.webhook(kind, session, time.time() - 301))
    # While a secret is being replaced, there is a signature for each.
    headers, body = stripe.webhook(kind, session)
    both = headers["stripe-signature"].replace(",v1=", ",v1=0000,v1=")
    assert stripe.provider.read_webhook({"stripe-signature": both}, body)
    # Bank transfers complete the checkout days before the money arrives.
    unpaid = session | {"payment_status": "unpaid"}
    assert stripe.provider.read_webhook(*stripe.webhook(kind, unpaid)) is None
    failed = stripe.webhook("checkout.session.async_payment_failed", unpaid)
    assert stripe.provider.read_webhook(*failed) == Expired(
        uuid.UUID(session["client_reference_id"])
    )


async def test_our_requests_are_valid_for_stripe():
    """Against the official mock server, which knows the real API and refuses unknown fields."""
    url = server("TEST_STRIPE_URL")
    stripe = Stripe("sk_test_1", "whsec_1", url)
    checkout = await stripe.create_checkout(new_order())
    assert checkout.ref.startswith("cs_")
    assert isinstance(await stripe.refund("pi_1", 1999, "a-long-key-1"), Refunded)
    await stripe.check(checkout.ref)
    await stripe.check_refund("pi_1")
    await stripe._client.aclose()


# --- Storage --------------------------------------------------------------------


@pytest.fixture(params=["local", "s3"])
async def storage(request, new_client):
    if request.param == "local":
        async with new_client() as client:
            yield SimpleNamespace(it=providers.file_storage(), http=client)
        return
    url = server("TEST_S3_URL")
    login = ("test", "testtesttest")
    bucket = f"test-{uuid.uuid4().hex}"
    admin = boto3.client(
        "s3",
        region_name="us-east-1",
        endpoint_url=url,
        aws_access_key_id=login[0],
        aws_secret_access_key=login[1],
        config=Config(s3={"addressing_style": "path"}),
    )
    admin.create_bucket(Bucket=bucket)
    async with httpx.AsyncClient() as client:
        yield SimpleNamespace(it=S3(bucket, "us-east-1", *login, url, None), http=client)


async def put(storage, upload, content):
    return await storage.http.request(
        upload.method, upload.url, content=content, headers=upload.headers
    )


async def test_a_file_comes_back(storage):
    key = f"{uuid.uuid4()}/{uuid.uuid4()}"
    content = os.urandom(300_000)
    assert await storage.it.size(key) is None
    sent = await put(storage, await storage.it.upload(key, len(content)), content)
    assert sent.is_success, sent.text
    assert await storage.it.size(key) == len(content)
    name = 'Résumé "final"; v2/../x.html'
    received = await storage.http.get(await storage.it.download(key, name))
    assert received.content == content
    # Saved and never shown, whatever the name says.
    assert received.headers["content-type"] == "application/octet-stream"
    disposition = received.headers["content-disposition"]
    assert disposition.startswith('attachment; filename="R_sum_ _final__ v2_.._x.html"; ')
    assert disposition.endswith(
        "filename*=UTF-8''R%C3%A9sum%C3%A9%20%22final%22%3B%20v2%2F..%2Fx.html"
    )
    await storage.it.delete(key)
    await storage.it.delete(key)
    assert await storage.it.size(key) is None


@pytest.mark.parametrize("content", [b"four", b"sixsix"])
async def test_only_the_announced_size_is_accepted(storage, content):
    key = f"a/{uuid.uuid4()}"
    sent = await put(storage, await storage.it.upload(key, 5), content)
    assert sent.is_client_error
    assert await storage.it.size(key) is None


async def test_addresses_cannot_be_changed(storage):
    first, second = f"a/{uuid.uuid4()}", f"a/{uuid.uuid4()}"
    upload = await storage.it.upload(first, 5)
    assert (await put(storage, upload, b"hello")).is_success
    changed = SimpleNamespace(**vars(upload) | {"url": upload.url.replace(first, second)})
    assert (await put(storage, changed, b"hello")).status_code == 403
    assert (await storage.http.get(upload.url)).status_code == 403
    download = await storage.it.download(first, "a.txt")
    assert (await storage.http.get(download)).content == b"hello"
    assert (await storage.http.get(download.replace("a.txt", "b.exe"))).status_code == 403
    overwrite = SimpleNamespace(method="PUT", url=download, headers={})
    assert (await put(storage, overwrite, b"12345")).status_code == 403


async def test_local_addresses_end(new_client, monkeypatch):
    local = providers.file_storage()
    upload = await local.upload("a/b", 5)
    download = await local.download("a/b", "a.txt")
    later = time.time() + 3601
    monkeypatch.setattr("app.providers.storage.local.time.time", lambda: later)
    assert (await new_client().put(upload.url, content=b"hello")).status_code == 403
    assert (await new_client().get(download)).status_code == 403
    with pytest.raises(ValueError, match="outside"):
        local.path("../secret")


# --- Email ----------------------------------------------------------------------


@pytest.fixture(params=["smtp", "sendgrid"])
def mailbox(request):
    """An email provider, and a way to see what arrived."""
    if request.param == "smtp":
        url = server("TEST_MAIL_URL")
        port = int(os.environ.get("SMTP_PORT", "1025"))

        async def read(address):
            async with httpx.AsyncClient(base_url=f"{url}/api/v1") as client:
                search = {"query": f"to:{address}"}
                (found,) = (await client.get("/search", params=search)).json()["messages"]
                mail = (await client.get(f"/message/{found['ID']}")).json()
            return mail["From"]["Address"], mail["Subject"], mail["Text"].strip(), mail["HTML"]

        host = os.environ.get("SMTP_HOST", "localhost")
        yield SimpleNamespace(it=Smtp("shop@example.com", host, port, None, None, False), read=read)
        return
    sent = {}

    def answer(request):
        assert request.headers["authorization"] == "Bearer SG.key"
        body = json.loads(request.content)
        text, html = (part["value"] for part in body["content"])
        address = body["personalizations"][0]["to"][0]["email"]
        sent[address] = body["from"]["email"], body["subject"], text, html
        return httpx.Response(202)

    async def read(address):
        return sent[address]

    transport = httpx.MockTransport(answer)
    yield SimpleNamespace(it=SendGrid("shop@example.com", "SG.key", transport), read=read)


async def test_an_email_arrives(mailbox):
    address = f"{uuid.uuid4().hex}@example.com"
    message = Message(address, "Your download: Ünicode", "Hello ü", "<p>Hello ü</p>")
    await mailbox.it.send(message)
    sender, subject, text, html = await mailbox.read(address)
    assert (sender, subject, text) == ("shop@example.com", message.subject, message.text)
    assert message.html in html


async def test_a_refused_email_is_an_error():
    transport = httpx.MockTransport(lambda _: httpx.Response(401))
    with pytest.raises(httpx.HTTPStatusError):
        await SendGrid("a@example.com", "x", transport).send(Message("b@example.com", "", "", ""))
