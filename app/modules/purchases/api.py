import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Header, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy import select

from app.db import Database
from app.errors import not_found
from app.jobs import enqueue
from app.modules.accounts.api import CurrentSeller, client_address
from app.modules.purchases import books, service
from app.modules.purchases.models import Purchase, Status
from app.pagination import Page, PageParams, paginate
from app.ratelimit import limit
from app.schemas import Email, Output

router = APIRouter(tags=["purchases"])

IdempotencyKey = Annotated[
    str,
    Header(
        alias="Idempotency-Key",
        pattern=r"^[A-Za-z0-9_-]{16,100}$",
        description="A new random value for each purchase. Send the same one to try again.",
    ),
]


class NewPurchase(BaseModel):
    email: Email


class PurchaseOut(Output):
    """What the buyer sees. The download link only goes to their email address."""

    id: uuid.UUID
    status: Status
    title: str
    checkout_url: str | None


class SaleOut(Output):
    id: uuid.UUID
    created_at: datetime
    title: str
    email: str
    amount_cents: int
    fee_cents: int
    currency: str
    status: Status
    problem: str | None
    provider: str


class Balance(BaseModel):
    currency: str
    amount_cents: int


@router.post("/products/{product_id}/purchases", status_code=201, response_model=PurchaseOut)
async def buy(
    product_id: uuid.UUID, body: NewPurchase, key: IdempotencyKey, request: Request
) -> Purchase:
    """Start a purchase. Send the buyer to `checkout_url` to pay."""
    await limit("buy", client_address(request), 30)
    return await service.buy(product_id, body.email, key)


@router.get("/purchases/{purchase_id}", response_model=PurchaseOut)
async def show_purchase(purchase_id: uuid.UUID, db: Database) -> Purchase:
    purchase = await db.get(Purchase, purchase_id)
    if purchase is None:
        raise not_found("Purchase")
    return purchase


@router.get("/downloads/{purchase_id}/{signature}", status_code=302)
async def download(purchase_id: uuid.UUID, signature: str, db: Database) -> RedirectResponse:
    """Go to the file, at an address that works for five minutes."""
    return RedirectResponse(await service.open_download(db, purchase_id, signature), 302)


@router.post("/webhooks/{provider}", status_code=204)
async def webhook(provider: str, request: Request) -> None:
    """For payment providers. They sign what they send."""
    await service.receive_webhook(provider, request.headers, await request.body())


@router.get("/my/sales", response_model=Page[SaleOut])
async def list_sales(db: Database, seller: CurrentSeller, page: PageParams) -> dict[str, Any]:
    mine = select(Purchase).where(Purchase.seller_id == seller.id)
    return await paginate(db, mine, page)


@router.post("/my/sales/{purchase_id}/refund", status_code=202, response_model=SaleOut)
async def refund(purchase_id: uuid.UUID, db: Database, seller: CurrentSeller) -> Purchase:
    """Give the money back, in the background. Doing this twice changes nothing."""
    purchase = await service.find_sale(db, seller.id, purchase_id)
    service.request_refund(db, purchase)
    return purchase


@router.post("/my/sales/{purchase_id}/email", status_code=202)
async def send_again(purchase_id: uuid.UUID, db: Database, seller: CurrentSeller) -> None:
    """Send the download link once more, if the purchase is paid."""
    purchase = await service.find_sale(db, seller.id, purchase_id)
    await limit("send-again", purchase.id, 3, 3600)
    enqueue(db, "send_file", purchase_id=str(purchase.id))


@router.get("/my/balance")
async def show_balance(db: Database, seller: CurrentSeller) -> list[Balance]:
    """What the platform owes you, according to the ledger."""
    owed = await books.owed_to(db, seller.id)
    return [Balance(currency=currency, amount_cents=amount) for currency, amount in owed.items()]
