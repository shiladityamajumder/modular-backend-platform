import asyncio
from datetime import timedelta

from sqlalchemy import func, select, update

from app.db import SessionLocal
from app.modules.accounts.jobs import delete_old_sessions
from app.modules.accounts.models import Seller, Session
from tests.conftest import PASSWORD


async def test_logging_in_and_out(anna, new_client):
    client = new_client()
    assert (await client.get("/my/account")).status_code == 401
    body = {"email": anna.email.upper(), "password": PASSWORD}
    response = await client.post("/sessions", json=body)
    assert response.status_code == 201
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=strict" in cookie
    assert (await client.get("/my/account")).json()["email"] == anna.email
    token = client.cookies["session"]
    assert (await client.delete("/sessions/current")).status_code == 204
    # The session is gone on the server too, so a copy of the cookie is useless.
    thief = new_client(cookie=f"session={token}")
    assert (await thief.get("/my/account")).status_code == 401
    assert (await anna.get("/my/account")).status_code == 200


async def test_wrong_logins_look_the_same(anna, buyer):
    answers = [
        await buyer.post("/sessions", json={"email": email, "password": "wrong wrong wrong"})
        for email in (anna.email, "nobody@example.com")
    ]
    assert {answer.status_code for answer in answers} == {401}
    assert answers[0].json() == answers[1].json()


async def test_an_email_belongs_to_one_account(new_client):
    body = {"email": "same@example.com", "name": "Anna", "password": PASSWORD}
    clients = [new_client() for _ in range(5)]
    answers = await asyncio.gather(*(client.post("/accounts", json=body) for client in clients))
    assert sorted(answer.status_code for answer in answers) == [201, 409, 409, 409, 409]


async def test_secrets_are_stored_as_hashes(anna):
    async with SessionLocal() as db:
        stored = (await db.scalars(select(Seller.password_hash))).one()
        token = (await db.scalars(select(Session.token_hash))).one()
    assert stored.startswith("$argon2id$")
    assert anna.cookies["session"].encode() not in token


async def test_old_sessions_end(anna):
    async with SessionLocal.begin() as db:
        await db.execute(update(Session).values(expires_at=func.now() - timedelta(seconds=1)))
    assert (await anna.get("/my/account")).status_code == 401
    await delete_old_sessions()
    async with SessionLocal() as db:
        assert await db.scalar(select(func.count()).select_from(Session)) == 0


async def test_errors_do_not_repeat_the_password(buyer):
    body = {"email": "a@example.com", "name": "A", "password": "short-pass"}
    response = await buyer.post("/accounts", json=body)
    assert response.status_code == 422
    assert "short-pass" not in response.text
