import uuid

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Entity
from app.modules.accounts.models import Seller


class File(Entity):
    """An upload. It may still be on its way, or replaced by a newer one."""

    __tablename__ = "files"

    product_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("products.id"), index=True)
    name: Mapped[str]
    size: Mapped[int] = mapped_column(BigInteger)

    @property
    def key(self) -> str:
        return f"{self.product_id}/{self.id}"


class Product(Entity):
    __tablename__ = "products"

    seller_id: Mapped[uuid.UUID] = mapped_column(ForeignKey(Seller.id), index=True)
    title: Mapped[str]
    description: Mapped[str]
    price_cents: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str]
    published: Mapped[bool] = mapped_column(default=False)
    # What buyers get. Files and products point at each other, so this constraint comes later.
    file_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey(File.id, use_alter=True), index=True
    )

    seller: Mapped[Seller] = relationship(lazy="raise")
    file: Mapped[File | None] = relationship(lazy="raise", foreign_keys=file_id)

    __table_args__ = (
        CheckConstraint("price_cents > 0", name="has_price"),
        CheckConstraint("file_id IS NOT NULL OR NOT published", name="published_has_file"),
        Index("ix_products_published", "id", postgresql_where=text("published")),
    )

    @property
    def seller_name(self) -> str:
        return self.seller.name

    @property
    def file_name(self) -> str | None:
        return self.file.name if self.file else None

    @property
    def file_size(self) -> int | None:
        return self.file.size if self.file else None
