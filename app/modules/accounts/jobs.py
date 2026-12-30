from sqlalchemy import delete

from app.db import SessionLocal, now
from app.jobs import housekeeping
from app.modules.accounts.models import Session


async def delete_old_sessions() -> None:
    async with SessionLocal.begin() as db:
        await db.execute(delete(Session).where(Session.expires_at < now()))


housekeeping.append(delete_old_sessions)
