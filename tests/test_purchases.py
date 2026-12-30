import asyncio
import re
import uuid
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select, update

from app import jobs, providers
from app.config import get_settings
from app.db import SessionLocal, now
from app.modules.ledger.service import balances
from app.modules.purchases import service
from app.modules.purchases.models import Purchase
from tests.conftest import buy, make_due, sell, send, upload, work

COMPANIES = pytest.mark.parametrize("name", ["stripe", "razorpay"])


async def load(purchase_id):
    async with SessionLocal() as db:
        return await db.get_one(Purchase, uuid.UUID(str(purchase_id)))


async def age(purchase_id, **time):
    """Pretend that a purchase was made earlier."""
    past = {
        field: getattr(Purchase, field) - timedelta(**time)
        for field in ("created_at", "checked_at", "expires_at")
    }
    async with SessionLocal.begin() as db:
        await db.execute(update(Purchase).where(Purchase.id == purchase_id).values(past))


async def book(account):
    async with SessionLocal() as db:
        return await balances(db, account)


@pytest.fixture
def shop(companies, configure, anna, buyer, outbox):
    """A purchase with one of the companies, until the payment page."""

    class Shop:
        async def open(self, name, **product):
            configure(payment_provider=name)
            self.name = name
            self.company = companies[name]
            self.product = await sell(anna, **product)
            response = await buy(buyer, self.product)
            assert response.status_code == 201, response.text
            self.id = response.json()["id"]
            self.ref = (await load(self.id)).checkout_ref
            return self

        async def pay(self, **options):
            webhook = await self.company.pay(self.ref, **options)
            assert (await send(buyer, self.name, webhook)).status_code == 204
            await work()
            return webhook

        async def status(self):
            return (await buyer.get(f"/purchases/{self.id}")).json()["status"]

        async def refund(self):
            return await anna.post(f"/my/sales/{self.id}/refund")

        async def sale(self):
            (sale,) = (await anna.get("/my/sales")).json()["items"]
            return sale

    return Shop()


async def test_the_whole_story(anna, buyer, outbox):
    """Buy, pay, download, refund. With the demo provider, exactly as a person would do it."""
    product = await sell(anna, title="<Tea> & more", content=b"the file")
    purchase = (await buy(buyer, product, "Buyer@Example.com")).json()
    assert purchase["status"] == "pending"
    site = httpx.AsyncClient(transport=buyer._transport, base_url="http://test")

    page = await site.get(purchase["checkout_url"])
    assert "&lt;Tea&gt; &amp; more" in page.text
    assert "10.00 USD" in page.text
    paid = await site.post(f"{purchase['checkout_url']}/pay")
    assert paid.status_code == 303
    assert paid.headers["location"] == f"http://test/?purchase={purchase['id']}"
    assert "Status: paid" in (await site.get(purchase["checkout_url"])).text
    await work()

    (email,) = outbox
    assert (email.to, email.subject) == ("buyer@example.com", "Your download: <Tea> & more")
    assert "&lt;Tea&gt; &amp; more" in email.html
    link = re.search(r"http://test/api/v1/downloads/\S+", email.text)[0]
    assert link in email.html
    file = await site.get(link, follow_redirects=True)
    assert file.content == b"the file"
    assert "book.pdf" in file.headers["content-disposition"]

    assert (await anna.get("/my/balance")).json() == [{"currency": "usd", "amount_cents": 900}]
    refund = await anna.post(f"/my/sales/{purchase['id']}/refund")
    assert (refund.status_code, refund.json()["status"]) == (202, "refunding")
    await work()
    assert (await anna.get("/my/sales")).json()["items"][0]["status"] == "refunded"
    assert (await anna.get("/my/balance")).json() == [{"currency": "usd", "amount_cents": 0}]
    assert outbox[-1].subject == "Refund: <Tea> & more"
    assert (await site.get(link)).status_code == 410


async def test_cancelling(anna, buyer, outbox):
    purchase = (await buy(buyer, await sell(anna))).json()
    await buyer.post(f"{purchase['checkout_url']}/cancel")
    await buyer.post(f"{purchase['checkout_url']}/pay")  # too late
    assert (await buyer.get(f"/purchases/{purchase['id']}")).json()["status"] == "expired"
    assert (await buyer.get("http://test/demo/unknown")).status_code == 404


@COMPANIES
async def test_a_webhook_that_arrives_ten_times_counts_once(shop, buyer, outbox, name):
    await shop.open(name)
    webhook = await shop.company.pay(shop.ref)
    answers = await asyncio.gather(*(send(buyer, name, webhook) for _ in range(10)))
    assert {answer.status_code for answer in answers} == {204}
    await work()
    assert await shop.status() == "paid"
    assert len(outbox) == 1
    assert await book(f"provider:{name}") == {"usd": 1000}
    assert await book("platform:fees") == {"usd": -100}


@COMPANIES
async def test_a_lost_webhook_is_noticed(shop, outbox, name):
    await shop.open(name)
    await shop.company.pay(shop.ref)  # and nobody tells us
    await service.check_open()
    assert await shop.status() == "pending"  # too early to ask
    await age(shop.id, minutes=6)
    shop.company.trouble = [500]
    await service.check_open()
    assert await shop.status() == "pending"
    await age(shop.id, minutes=6)
    await asyncio.gather(*(service.check_open() for _ in range(5)))
    await work()
    assert await shop.status() == "paid"
    assert len(outbox) == 1


async def test_old_purchases_are_checked_less_often(shop):
    await shop.open("stripe")
    await age(shop.id, days=1)
    await service.check_open()
    first = (await load(shop.id)).checked_at
    async with SessionLocal.begin() as db:
        await db.execute(update(Purchase).values(checked_at=now() - timedelta(hours=2)))
    await service.check_open()
    assert (await load(shop.id)).checked_at < first


@COMPANIES
async def test_money_that_arrives_late_is_still_accepted(shop, buyer, outbox, name):
    await shop.open(name)
    await send(buyer, name, await shop.company.expire(shop.ref))
    assert await shop.status() == "expired"
    expired = await shop.company.expire(shop.ref)
    await shop.pay()
    assert await shop.status() == "paid"
    await send(buyer, name, expired)  # in the wrong order
    assert await shop.status() == "paid"
    assert len(outbox) == 1


@COMPANIES
async def test_a_wrong_amount_needs_a_person(shop, outbox, name):
    await shop.open(name)
    await shop.pay(amount=1)
    sale = await shop.sale()
    assert (sale["status"], sale["problem"]) == ("review", "wrong_amount")
    assert outbox == []
    assert await book(f"provider:{name}") == {}
    assert (await shop.refund()).json()["code"] == "not_paid"


async def test_moving_to_another_provider(shop, companies, configure, anna, buyer, outbox):
    """Purchases stay where they were made. This is the reason for the whole design."""
    await shop.open("stripe")
    configure(payment_provider="razorpay")
    second = (await buy(buyer, shop.product)).json()
    assert second["checkout_url"].startswith("https://rzp.test/")
    await shop.pay()
    assert await shop.status() == "paid"
    await shop.refund()
    await work()
    assert await shop.status() == "refunded"
    assert len(companies["stripe"].refunds) == 1
    assert companies["razorpay"].refunds == {}


async def test_a_provider_cannot_change_purchases_of_another(shop, companies, buyer):
    await shop.open("stripe")
    razorpay = companies["razorpay"]
    link = {"status": "paid", "reference_id": shop.id, "amount_paid": 1000, "currency": "USD"}
    webhook = razorpay.webhook("payment_link.paid", payment_link=link, payment={"id": "pay_1"})
    assert (await send(buyer, "razorpay", webhook)).status_code == 204
    assert await shop.status() == "pending"


async def test_webhooks_need_a_signature(companies, buyer):
    bad = {"stripe-signature": "t=1,v1=0"}, b"{}"
    response = await send(buyer, "stripe", bad)
    assert (response.status_code, response.json()["code"]) == (400, "invalid_signature")
    assert (await send(buyer, "paypal", bad)).status_code == 404


# --- Buying twice, or almost ----------------------------------------------------


async def test_the_same_key_buys_once(companies, configure, anna, buyer):
    configure(payment_provider="razorpay")
    product = await sell(anna)
    key = uuid.uuid4().hex
    answers = await asyncio.gather(*(buy(buyer, product, key=key) for _ in range(8)))
    assert {answer.status_code for answer in answers} == {201}
    assert len({answer.json()["checkout_url"] for answer in answers}) == 1
    assert len(companies["razorpay"].links) == 1
    other = await buy(buyer, product, "else@example.com", key)
    assert (other.status_code, other.json()["code"]) == (409, "key_reused")


@COMPANIES
async def test_an_outage_while_buying(companies, configure, anna, buyer, name):
    configure(payment_provider=name)
    product = await sell(anna)
    key = uuid.uuid4().hex
    companies[name].lose_answers = True
    response = await buy(buyer, product, key=key)
    assert (response.status_code, response.headers["retry-after"]) == (503, "5")
    companies[name].lose_answers = False
    # Even a new price does not matter: the purchase was saved with the old one.
    await anna.patch(f"/my/products/{product['id']}", json={"price_cents": 5000})
    assert (await buy(buyer, product, key=key)).status_code == 201
    assert len(getattr(companies[name], "sessions", getattr(companies[name], "links", 0))) == 1


async def test_a_refused_checkout(companies, configure, anna, buyer):
    configure(payment_provider="stripe")
    companies["stripe"].trouble = [400]
    response = await buy(buyer, await sell(anna))
    assert (response.status_code, response.json()["code"]) == (502, "payment_refused")
    async with SessionLocal() as db:
        purchase = (await db.scalars(select(Purchase))).one()
    await age(purchase.id, hours=3)
    await service.check_open()
    assert (await load(purchase.id)).status == "expired"


# --- Refunds --------------------------------------------------------------------


@COMPANIES
async def test_a_refund_with_a_lost_answer(shop, outbox, name):
    await shop.open(name)
    await shop.pay()
    answers = await asyncio.gather(*(shop.refund() for _ in range(5)))
    assert {answer.status_code for answer in answers} == {202}
    shop.company.lose_answers = True
    await work()
    assert await shop.status() == "refunding"
    shop.company.lose_answers = False
    await make_due()
    await work()
    assert await shop.status() == "refunded"
    assert len(shop.company.refunds) == 1
    assert len(outbox) == 2
    assert await book(f"provider:{name}") == {"usd": 0}


@COMPANIES
async def test_a_refund_that_fails_can_be_repeated(shop, buyer, name):
    await shop.open(name)
    await shop.pay()
    shop.company.refund_status = "pending"
    await shop.refund()
    await work()
    assert await shop.status() == "refunding"
    payment = (await load(shop.id)).payment_ref
    await send(buyer, name, await shop.company.finish_refund(payment, status="failed"))
    sale = await shop.sale()
    assert (sale["status"], sale["problem"]) == ("paid", "refund_failed: failed")
    shop.company.refund_status = "succeeded" if name == "stripe" else "processed"
    await shop.refund()
    await work()
    sale = await shop.sale()
    assert (sale["status"], sale["problem"]) == ("refunded", None)


@COMPANIES
async def test_a_slow_refund_whose_webhook_is_lost(shop, name):
    await shop.open(name)
    await shop.pay()
    shop.company.refund_status = "pending"
    await shop.refund()
    await work()
    await shop.company.finish_refund((await load(shop.id)).payment_ref)
    await age(shop.id, minutes=6)
    await service.check_open()
    assert await shop.status() == "refunded"


@COMPANIES
async def test_somebody_refunds_on_the_website_of_the_provider(shop, buyer, name):
    await shop.open(name)
    await shop.pay()
    payment = (await load(shop.id)).payment_ref
    await shop.company.provider.refund(payment, 1000, "made-elsewhere")
    await shop.refund()  # at the same time, we try it too
    await work()
    assert await shop.status() == "refunded"
    assert len(shop.company.refunds) == 1


@COMPANIES
async def test_refund_surprises(shop, buyer, name):
    await shop.open(name)
    await shop.pay()
    payment = (await load(shop.id)).payment_ref
    await shop.company.provider.refund(payment, 1000, "made-elsewhere")
    # Only a part of it: our books cannot know why, so a person has to look.
    await send(buyer, name, await shop.company.finish_refund(payment, amount=500))
    sale = await shop.sale()
    assert (sale["status"], sale["problem"]) == ("paid", "partial_refund")
    await send(buyer, name, await shop.company.finish_refund(payment, amount=1000))
    assert await shop.status() == "refunded"
    # Days later, the bank of the buyer sends the money back.
    await send(buyer, name, await shop.company.finish_refund(payment, status="failed"))
    assert (await shop.sale())["problem"] == "refund_returned"


@COMPANIES
async def test_a_refund_that_the_provider_refuses(shop, name):
    await shop.open(name)
    await shop.pay()
    await shop.refund()
    shop.company.trouble = [400]
    await work()
    sale = await shop.sale()
    assert (sale["status"], sale["problem"]) == ("paid", "refund_failed: no")


async def test_a_provider_without_keys(shop, companies, monkeypatch):
    """Its keys were removed too early. Everything waits until they are back."""
    await shop.open("stripe")
    await shop.pay()
    await shop.refund()
    before = providers.payment_providers
    monkeypatch.setattr(providers, "payment_providers", dict)
    await work()
    await age(shop.id, minutes=6)
    await service.check_open()
    assert await shop.status() == "refunding"
    monkeypatch.setattr(providers, "payment_providers", before)
    await make_due()
    await work()
    assert await shop.status() == "refunded"


# --- Rights ---------------------------------------------------------------------


async def test_sellers_only_see_their_own_sales(shop, new_seller, buyer):
    await shop.open("stripe")
    await shop.pay()
    other = await new_seller()
    assert (await other.get("/my/sales")).json()["items"] == []
    assert (await other.get("/my/balance")).json() == []
    for action in ("refund", "email"):
        assert (await other.post(f"/my/sales/{shop.id}/{action}")).status_code == 404
        assert (await buyer.post(f"/my/sales/{shop.id}/{action}")).status_code == 401


async def test_the_buyer_page_reveals_nothing(shop, buyer):
    await shop.open("stripe")
    await shop.pay()
    shown = (await buyer.get(f"/purchases/{shop.id}")).json()
    assert set(shown) == {"id", "status", "title", "checkout_url"}
    assert (await buyer.get(f"/purchases/{uuid.uuid4()}")).status_code == 404


async def test_download_links(shop, anna, buyer, outbox):
    await shop.open("stripe")
    link = service.download_link(uuid.UUID(shop.id))
    assert (await buyer.get(link)).status_code == 410  # not paid
    await shop.pay()
    assert (await buyer.get(link)).status_code == 302
    assert (await buyer.get(link[:-1] + "x")).status_code == 404
    assert (await buyer.get(link.replace(shop.id, str(uuid.uuid4())))).status_code == 404
    # The buyer keeps access when the product is no longer sold, and gets new versions.
    await anna.patch(f"/my/products/{shop.product['id']}", json={"published": False})
    await upload(anna, shop.product["id"], b"second edition")
    file = await buyer.get(link, follow_redirects=True)
    assert file.content == b"second edition"
    await anna.post(f"/my/sales/{shop.id}/email")
    await work()
    assert [email.text for email in outbox] == [outbox[0].text] * 2


async def test_the_fee_follows_the_settings(companies, configure, anna, buyer):
    configure(payment_provider="stripe", fee_percent=0)
    purchase = (await buy(buyer, await sell(anna, price_cents=999))).json()
    ref = (await load(purchase["id"])).checkout_ref
    await send(buyer, "stripe", await companies["stripe"].pay(ref))
    assert await book("platform:fees") == {}
    assert (await anna.get("/my/balance")).json()[0]["amount_cents"] == 999
    assert get_settings().fee_percent == 10


async def test_a_crash_leaves_nothing_half_done(shop, buyer, monkeypatch):
    """If the ledger fails, then the purchase is not paid either, and the provider tries again."""
    await shop.open("stripe")
    webhook = await shop.company.pay(shop.ref)

    async def broken(*_):
        raise RuntimeError("no power")

    with monkeypatch.context() as patch:
        patch.setattr(service.books, "sale", broken)
        assert (await send(buyer, "stripe", webhook)).status_code == 500
    assert await shop.status() == "pending"
    assert not await jobs.run_next()
    assert (await send(buyer, "stripe", webhook)).status_code == 204
    assert await shop.status() == "paid"
