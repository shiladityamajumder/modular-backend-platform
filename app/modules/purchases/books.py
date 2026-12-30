"""How sales and refunds look in the ledger."""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.ledger.service import balances, record
from app.modules.purchases.models import Purchase

FEES = "platform:fees"


def _seller(seller_id: uuid.UUID) -> str:
    return f"seller:{seller_id}"


def _amounts(purchase: Purchase) -> dict[str, int]:
    """The provider holds the money. We owe it to the seller, except for our fee."""
    return {
        f"provider:{purchase.provider}": purchase.amount_cents,
        _seller(purchase.seller_id): purchase.fee_cents - purchase.amount_cents,
        FEES: -purchase.fee_cents,
    }


async def sale(db: AsyncSession, purchase: Purchase) -> None:
    await record(db, f"sale:{purchase.id}", purchase.currency, _amounts(purchase))


async def refund(db: AsyncSession, purchase: Purchase) -> None:
    """The exact opposite of the sale. The seller gets the fee back too."""
    opposite = {account: -amount for account, amount in _amounts(purchase).items()}
    await record(db, f"refund:{purchase.id}", purchase.currency, opposite)


async def owed_to(db: AsyncSession, seller_id: uuid.UUID) -> dict[str, int]:
    found = await balances(db, _seller(seller_id))
    return {currency: -amount for currency, amount in found.items()}
