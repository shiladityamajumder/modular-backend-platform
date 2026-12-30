import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.config import get_settings
from app.db import Database
from app.modules.accounts.api import CurrentSeller
from app.modules.catalog import service
from app.modules.catalog.models import Product
from app.pagination import Page, PageParams, paginate
from app.schemas import Line, Output, Text

router = APIRouter(tags=["catalog"])

LOWEST_PRICE = 100
HIGHEST_PRICE = 1_000_000


class ProductOut(Output):
    id: uuid.UUID
    title: str
    description: str
    price_cents: int
    currency: str
    seller_name: str
    file_name: str | None
    file_size: int | None


class MyProductOut(ProductOut):
    published: bool
    created_at: datetime


class NewProduct(BaseModel):
    title: Line
    description: Text = ""
    price_cents: int = Field(ge=LOWEST_PRICE, le=HIGHEST_PRICE)


class ProductChanges(BaseModel):
    """What you leave out stays as it is."""

    title: Line | None = None
    description: Text | None = None
    price_cents: int | None = Field(None, ge=LOWEST_PRICE, le=HIGHEST_PRICE)
    published: bool | None = None


class NewFile(BaseModel):
    name: Line
    size: int = Field(ge=1, le=get_settings().max_file_bytes, description="In bytes")


class UploadOut(BaseModel):
    file_id: uuid.UUID
    method: str
    url: str
    headers: dict[str, str]


@router.get("/products", response_model=Page[ProductOut])
async def list_products(db: Database, page: PageParams) -> dict[str, Any]:
    return await paginate(db, service.products().where(Product.published), page)


@router.get("/products/{product_id}", response_model=ProductOut)
async def show_product(product_id: uuid.UUID, db: Database) -> Product:
    return await service.find_published(db, product_id)


@router.get("/my/products", response_model=Page[MyProductOut])
async def list_my_products(db: Database, seller: CurrentSeller, page: PageParams) -> dict[str, Any]:
    return await paginate(db, service.products().where(Product.seller_id == seller.id), page)


@router.post("/my/products", status_code=201, response_model=MyProductOut)
async def create_product(body: NewProduct, db: Database, seller: CurrentSeller) -> Product:
    """Create a draft. Upload its file next, and then publish it."""
    return await service.create(db, seller.id, body.title, body.description, body.price_cents)


@router.patch("/my/products/{product_id}", response_model=MyProductOut)
async def change_product(
    product_id: uuid.UUID, body: ProductChanges, db: Database, seller: CurrentSeller
) -> Product:
    product = await service.find_own(db, seller.id, product_id)
    await service.change(product, body.model_dump(exclude_none=True))
    return product


@router.post("/my/products/{product_id}/files", status_code=201)
async def start_upload(
    product_id: uuid.UUID, body: NewFile, db: Database, seller: CurrentSeller
) -> UploadOut:
    """Get an address to send the file to. It goes to the storage, and not through this API."""
    product = await service.find_own(db, seller.id, product_id)
    file, upload = await service.start_upload(db, product, body.name, body.size)
    return UploadOut(file_id=file.id, method=upload.method, url=upload.url, headers=upload.headers)


@router.post("/my/products/{product_id}/files/{file_id}/finish", response_model=MyProductOut)
async def finish_upload(
    product_id: uuid.UUID, file_id: uuid.UUID, db: Database, seller: CurrentSeller
) -> Product:
    """Say that the upload is complete. It replaces the previous file, if there was one."""
    product = await service.find_own(db, seller.id, product_id)
    await service.finish_upload(db, product, file_id)
    return product
