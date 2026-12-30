import uuid

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app import providers
from app.config import get_settings
from app.errors import Problem, not_found
from app.modules.catalog.models import File, Product
from app.providers.storage.base import Upload


def products() -> Select[Product]:
    return select(Product).options(joinedload(Product.seller), joinedload(Product.file))


async def find_published(db: AsyncSession, product_id: uuid.UUID) -> Product:
    product = await db.scalar(products().where(Product.id == product_id, Product.published))
    if product is None:
        raise not_found("Product")
    return product


async def find_own(db: AsyncSession, seller_id: uuid.UUID, product_id: uuid.UUID) -> Product:
    """Find and lock a product. Those of other sellers do not seem to exist."""
    product = await db.scalar(
        products()
        .where(Product.id == product_id, Product.seller_id == seller_id)
        .with_for_update(of=Product)
    )
    if product is None:
        raise not_found("Product")
    return product


async def create(
    db: AsyncSession, seller_id: uuid.UUID, title: str, description: str, price_cents: int
) -> Product:
    product = Product(
        seller_id=seller_id,
        title=title,
        description=description,
        price_cents=price_cents,
        currency=get_settings().currency,
    )
    db.add(product)
    await db.flush()
    return await find_own(db, seller_id, product.id)


async def change(product: Product, changes: dict[str, object]) -> None:
    if changes.get("published") and product.file_id is None:
        raise Problem(409, "no_file", "Upload the file before you publish the product.")
    for name, value in changes.items():
        setattr(product, name, value)


async def start_upload(
    db: AsyncSession, product: Product, name: str, size: int
) -> tuple[File, Upload]:
    file = File(product_id=product.id, name=name, size=size)
    db.add(file)
    await db.flush()
    return file, await providers.file_storage().upload(file.key, size)


async def finish_upload(db: AsyncSession, product: Product, file_id: uuid.UUID) -> None:
    """Give this file to buyers from now on, if it really arrived."""
    file = await db.scalar(
        select(File).where(File.id == file_id, File.product_id == product.id).with_for_update()
    )
    if file is None:
        raise not_found("File")
    if await providers.file_storage().size(file.key) != file.size:
        raise Problem(409, "not_uploaded", "The file has not arrived completely.")
    product.file = file
    await db.flush()


async def download_url(db: AsyncSession, product_id: uuid.UUID) -> str:
    """A short-lived address of the file, also for products that are no longer sold."""
    file = await db.scalar(
        select(File).join(Product, Product.file_id == File.id).where(Product.id == product_id)
    )
    if file is None:
        raise not_found("File")
    return await providers.file_storage().download(file.key, file.name)
