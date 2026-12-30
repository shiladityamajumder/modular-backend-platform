from datetime import timedelta

from sqlalchemy import exists, select

from app import providers
from app.db import SessionLocal, now
from app.jobs import housekeeping
from app.modules.catalog.models import File, Product


async def delete_unused_files() -> None:
    """Delete uploads that were never finished, and files that a newer one replaced."""
    unused = (
        select(File)
        .where(
            File.created_at < now() - timedelta(days=1),
            ~exists().where(Product.file_id == File.id),
        )
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    while True:
        async with SessionLocal.begin() as db:
            file = await db.scalar(unused)
            if file is None:
                return
            # First the row: the database refuses if a product started to use the file just now.
            await db.delete(file)
            await db.flush()
            await providers.file_storage().delete(file.key)


housekeeping.append(delete_unused_files)
