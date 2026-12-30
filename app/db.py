"""Database engine, sessions, and the base class of all tables."""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import Depends
from sqlalchemy import DateTime, MetaData
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.config import get_settings

engine = create_async_engine(
    get_settings().database_url,
    pool_size=get_settings().db_pool_size,
    max_overflow=0,
    pool_timeout=10,
    pool_pre_ping=True,
    connect_args={"server_settings": {"statement_timeout": "15000"}, "command_timeout": 20},
)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


def now() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    # Fixed names, so that migrations can refer to constraints.
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_N_name)s",
            "pk": "pk_%(table_name)s",
        }
    )
    type_annotation_map = {  # noqa: RUF012 - SQLAlchemy reads it as is
        datetime: DateTime(timezone=True),
        dict[str, Any]: JSONB,
    }


class Entity(Base):
    __abstract__ = True

    # UUIDv7 keys cannot be guessed, and sort by creation time.
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    created_at: Mapped[datetime] = mapped_column(default=now)


async def get_db() -> AsyncIterator[AsyncSession]:
    """One transaction for each request. It is committed before the response is sent."""
    async with SessionLocal.begin() as session:
        yield session


Database = Annotated[AsyncSession, Depends(get_db, scope="function")]
