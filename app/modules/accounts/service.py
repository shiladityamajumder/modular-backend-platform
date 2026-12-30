import asyncio
import hashlib
import secrets
from datetime import timedelta

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import now
from app.errors import Problem
from app.modules.accounts.models import Seller, Session

SESSION_DAYS = 14
_passwords = PasswordHasher()
# Checked when there is no such account, so that the answer takes equally long.
_NOBODY = _passwords.hash(secrets.token_urlsafe())


def _hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


async def sign_up(db: AsyncSession, email: str, name: str, password: str) -> Seller:
    values = {
        "email": email,
        "name": name,
        "password_hash": await asyncio.to_thread(_passwords.hash, password),
    }
    seller: Seller | None = await db.scalar(
        insert(Seller).values(values).on_conflict_do_nothing().returning(Seller)
    )
    if seller is None:
        raise Problem(409, "email_taken", "There is already an account with this email.")
    return seller


async def check_password(db: AsyncSession, email: str, password: str) -> Seller:
    seller = await db.scalar(select(Seller).where(Seller.email == email))
    expected = seller.password_hash if seller else _NOBODY
    try:
        await asyncio.to_thread(_passwords.verify, expected, password)
    except VerificationError:
        seller = None
    if seller is None:
        raise Problem(401, "wrong_login", "The email or the password is wrong.")
    return seller


async def start_session(db: AsyncSession, seller: Seller) -> str:
    token = secrets.token_urlsafe(32)
    expires_at = now() + timedelta(days=SESSION_DAYS)
    db.add(Session(token_hash=_hash(token), seller_id=seller.id, expires_at=expires_at))
    return token


async def find_seller(db: AsyncSession, token: str) -> Seller | None:
    seller: Seller | None = await db.scalar(
        select(Seller)
        .join(Session, Session.seller_id == Seller.id)
        .where(Session.token_hash == _hash(token), Session.expires_at > now())
    )
    return seller


async def end_session(db: AsyncSession, token: str) -> None:
    await db.execute(delete(Session).where(Session.token_hash == _hash(token)))
