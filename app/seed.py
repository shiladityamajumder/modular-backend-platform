"""Adds a seller and some products to try things with: `python -m app.seed`."""

import asyncio

from sqlalchemy import select

from app import providers
from app.config import get_settings
from app.db import SessionLocal, engine
from app.modules.accounts.models import Seller
from app.modules.accounts.service import sign_up
from app.modules.catalog import service
from app.providers.storage.local import Local

EMAIL = "seller@example.com"
PASSWORD = "demo-password"  # noqa: S105
PRODUCTS = (
    ("Icon set", "240 icons for maps, as SVG files.", 1900, "icons.svg"),
    ("Sourdough for beginners", "A short book with twelve recipes.", 1250, "sourdough.txt"),
    ("Budget template", "One year on one page.", 500, "budget.csv"),
)


async def add_examples() -> bool:
    """Return False if they are already there."""
    storage = providers.file_storage()
    if get_settings().is_production or not isinstance(storage, Local):
        raise SystemExit("Only for development, with files on this computer.")
    async with SessionLocal.begin() as db:
        if await db.scalar(select(Seller).where(Seller.email == EMAIL)):
            return False
        seller = await sign_up(db, EMAIL, "Demo Studio", PASSWORD)
        for title, description, price_cents, name in PRODUCTS:
            product = await service.create(db, seller.id, title, description, price_cents)
            content = f"This is where {name} would be.\n".encode()
            file, _ = await service.start_upload(db, product, name, len(content))
            path = storage.path(file.key)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            await service.finish_upload(db, product, file.id)
            await service.change(product, {"published": True})
    return True


async def main() -> None:
    added = await add_examples()
    print(f"Log in with {EMAIL} and {PASSWORD}" if added else "The examples are already there.")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
