"""Each test process gets its own database and Redis database, so they can run in parallel."""

import asyncio
import os
import tempfile
import uuid
from pathlib import Path

WORKER = os.environ.get("PYTEST_XDIST_WORKER", "gw0")
# Parallel test processes inherit the variables changed below, so remember the original ones.
SERVER = os.environ.setdefault(
    "TEST_DATABASE_SERVER",
    os.environ.get("DATABASE_URL", "postgresql+asyncpg://app:app@localhost:5432/app"),
)
REDIS = os.environ.setdefault(
    "TEST_REDIS_SERVER", os.environ.get("REDIS_URL", "redis://localhost:6379/0")
)
DATABASE = f"test_{WORKER}"
FILES = tempfile.TemporaryDirectory(prefix="files-")

os.environ.update(
    ENVIRONMENT="test",
    DATABASE_URL=f"{SERVER.rsplit('/', 1)[0]}/{DATABASE}",
    DB_POOL_SIZE="30",
    REDIS_URL=f"{REDIS.rsplit('/', 1)[0]}/{int(WORKER[2:]) + 1}",
    RATE_LIMITS="false",
    PUBLIC_URL="http://test",
    STORAGE_FOLDER=FILES.name,
)

import httpx  # noqa: E402
import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import func, text, update  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402

from app import jobs, providers  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import Base, SessionLocal, engine  # noqa: E402
from app.main import create_app  # noqa: E402
from app.modules.purchases import service  # noqa: E402
from app.redis_client import redis  # noqa: E402
from app.registry import import_all  # noqa: E402
from tests.fakes import FakeRazorpay, FakeStripe  # noqa: E402

API = "/api/v1"
PASSWORD = "correct horse battery"


async def _recreate_database():
    server = create_async_engine(SERVER, isolation_level="AUTOCOMMIT")
    async with server.connect() as connection:
        await connection.execute(text(f"DROP DATABASE IF EXISTS {DATABASE} WITH (FORCE)"))
        await connection.execute(text(f"CREATE DATABASE {DATABASE}"))
    await server.dispose()


@pytest.fixture(scope="session", autouse=True)
def database():
    asyncio.run(_recreate_database())
    command.upgrade(Config(Path(__file__).parent.parent / "alembic.ini"), "head")
    import_all("jobs")
    yield
    FILES.cleanup()


@pytest.fixture(autouse=True)
async def clean():
    async with engine.begin() as connection:
        # Switches the triggers off, because nobody else may delete from the ledger.
        await connection.execute(text("SET LOCAL session_replication_role = replica"))
        for table in Base.metadata.tables.values():
            await connection.execute(table.delete())
    await redis.flushdb()


@pytest.fixture(scope="session")
async def application():
    yield create_app()
    await engine.dispose()
    await redis.aclose()


@pytest.fixture
def new_client(application):
    def make(**headers):
        transport = httpx.ASGITransport(application, raise_app_exceptions=False)
        return httpx.AsyncClient(transport=transport, base_url=f"http://test{API}", headers=headers)

    return make


@pytest.fixture
def buyer(new_client):
    return new_client()


@pytest.fixture
def new_seller(new_client):
    async def make(name="Anna"):
        client = new_client()
        body = {"email": f"{uuid.uuid4().hex}@example.com", "name": name, "password": PASSWORD}
        response = await client.post("/accounts", json=body)
        assert response.status_code == 201, response.text
        client.email = body["email"]
        return client

    return make


@pytest.fixture
async def anna(new_seller):
    return await new_seller()


@pytest.fixture
def outbox(monkeypatch):
    """Emails that would have been sent."""
    sent = []

    class Outbox:
        async def send(self, message):
            sent.append(message)

    monkeypatch.setattr(providers, "email_sender", Outbox)
    return sent


@pytest.fixture
def companies(monkeypatch):
    """The platform has keys for these, next to the demo provider."""
    fakes = {"stripe": FakeStripe(), "razorpay": FakeRazorpay()}
    found = {name: fake.provider for name, fake in fakes.items()}
    demo = {"demo": providers.payment_providers()["demo"]}
    monkeypatch.setattr(providers, "payment_providers", lambda: found | demo)
    return fakes


@pytest.fixture
def configure(monkeypatch):
    """Change settings of the purchases module."""

    def change(**settings):
        changed = get_settings().model_copy(update=settings)
        monkeypatch.setattr(service, "get_settings", lambda: changed)

    return change


async def upload(seller, product_id, content=b"hello", name="book.pdf"):
    path = f"/my/products/{product_id}/files"
    started = (await seller.post(path, json={"name": name, "size": len(content)})).json()
    sent = await seller.request(started["method"], started["url"], content=content)
    assert sent.status_code == 204, sent.text
    response = await seller.post(f"{path}/{started['file_id']}/finish")
    assert response.status_code == 200, response.text
    return response.json()


async def sell(seller, title="Book", price_cents=1000, content=b"hello"):
    """Create and publish a product."""
    body = {"title": title, "price_cents": price_cents}
    product = (await seller.post("/my/products", json=body)).json()
    await upload(seller, product["id"], content)
    response = await seller.patch(f"/my/products/{product['id']}", json={"published": True})
    assert response.status_code == 200, response.text
    return response.json()


async def buy(client, product, email="buyer@example.com", key=None):
    return await client.post(
        f"/products/{product['id']}/purchases",
        json={"email": email},
        headers={"Idempotency-Key": key or uuid.uuid4().hex},
    )


async def send(client, name, webhook):
    headers, body = webhook
    return await client.post(f"/webhooks/{name}", content=body, headers=headers)


async def make_due():
    """Pretend that all failed jobs have waited long enough."""
    async with SessionLocal.begin() as db:
        await db.execute(
            update(jobs.Job).where(jobs.Job.failed_at.is_(None)).values(run_at=func.now())
        )


async def work():
    """Run jobs until none is due, like the worker does."""
    while await jobs.run_next():
        pass
