import uuid
from datetime import datetime

from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, Entity


class Seller(Entity):
    __tablename__ = "sellers"

    email: Mapped[str] = mapped_column(unique=True)
    name: Mapped[str]
    password_hash: Mapped[str]


class Session(Base):
    __tablename__ = "sessions"

    # Only a hash, so a copy of the database is not enough to log in.
    token_hash: Mapped[bytes] = mapped_column(primary_key=True)
    seller_id: Mapped[uuid.UUID] = mapped_column(ForeignKey(Seller.id), index=True)
    expires_at: Mapped[datetime] = mapped_column(index=True)
