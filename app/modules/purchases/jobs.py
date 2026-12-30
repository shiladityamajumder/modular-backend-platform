import uuid

from app import mail
from app.db import SessionLocal
from app.jobs import housekeeping, job
from app.modules.purchases import service
from app.modules.purchases.models import Purchase

housekeeping.append(service.check_open)


async def _find(purchase_id: str) -> Purchase:
    async with SessionLocal() as db:
        return await db.get_one(Purchase, uuid.UUID(purchase_id))


@job("send_file")
async def send_file(purchase_id: str) -> None:
    purchase = await _find(purchase_id)
    if purchase.status == "paid":
        link = service.download_link(purchase.id)
        subject = f"Your download: {purchase.title}"
        await mail.send(purchase.email, subject, "purchase", title=purchase.title, link=link)


@job("send_refund_notice")
async def send_refund_notice(purchase_id: str) -> None:
    purchase = await _find(purchase_id)
    subject = f"Refund: {purchase.title}"
    await mail.send(purchase.email, subject, "refund", title=purchase.title)


@job("refund")
async def refund(purchase_id: str) -> None:
    await service.refund(uuid.UUID(purchase_id))
