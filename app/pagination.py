"""Pages that stay correct while new rows arrive, and are fast however far you go."""

import uuid
from collections.abc import Sequence
from typing import Annotated, Any

from fastapi import Query
from pydantic import BaseModel
from sqlalchemy import Select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import Entity


class Page[T](BaseModel):
    items: list[T]
    next_cursor: uuid.UUID | None


class PageQuery(BaseModel):
    limit: int = Query(20, ge=1, le=100)
    cursor: uuid.UUID | None = Query(None, description="`next_cursor` of the previous page")


PageParams = Annotated[PageQuery, Query()]


async def paginate[E: Entity](
    db: AsyncSession, statement: Select[E], page: PageQuery
) -> dict[str, Any]:
    """Newest first. Ids sort by creation time, so the last id is all we need to continue."""
    entity: type[E] = statement.column_descriptions[0]["entity"]
    if page.cursor:
        statement = statement.where(entity.id < page.cursor)
    rows: Sequence[E] = (
        await db.scalars(statement.order_by(entity.id.desc()).limit(page.limit + 1))
    ).all()
    items = rows[: page.limit]
    return {"items": items, "next_cursor": items[-1].id if len(rows) > page.limit else None}
