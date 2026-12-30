import httpx
import pytest
from pydantic import ValidationError
from redis.exceptions import ConnectionError as RedisDown
from sqlalchemy.exc import OperationalError

from app import providers, ratelimit
from app.config import Settings, get_settings
from app.main import create_app
from app.modules.catalog import service as catalog
from app.seed import PRODUCTS, add_examples
from tests.conftest import buy, sell

SECRET = "x" * 32


@pytest.fixture
def limits(monkeypatch):
    changed = get_settings().model_copy(update={"rate_limits": True})
    monkeypatch.setattr(ratelimit, "get_settings", lambda: changed)


async def test_page_and_headers(new_client):
    page = await new_client().get("http://test/")
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert page.headers["x-content-type-options"] == "nosniff"
    answer = await new_client(**{"X-Request-ID": "my-id"}).get("/products")
    assert answer.headers["x-request-id"] == "my-id"
    assert answer.headers["cache-control"] == "no-store"


async def test_health_and_metrics(new_client, anna, monkeypatch):
    client = new_client()
    await sell(anna)
    assert (await client.get("http://test/health/live")).status_code == 200
    assert (await client.get("http://test/health/ready")).status_code == 200
    metrics = (await client.get("http://test/metrics")).text
    assert 'route="/api/v1/my/products/{product_id}"' in metrics
    assert "jobs_waiting 0.0" in metrics

    def broken():
        raise OSError

    monkeypatch.setattr("app.main.SessionLocal", broken)
    monkeypatch.setattr("app.main.backlog", broken)
    assert (await client.get("http://test/health/ready")).status_code == 503
    assert (await client.get("http://test/metrics")).status_code == 200


async def test_examples(buyer, outbox):
    assert await add_examples()
    assert not await add_examples()
    shown = (await buyer.get("/products")).json()["items"]
    assert {product["title"] for product in shown} == {product[0] for product in PRODUCTS}
    assert (await buy(buyer, shown[0])).status_code == 201


async def test_large_requests_are_refused(anna):
    body = {"title": "a", "description": "x" * 1_000_001, "price_cents": 100}
    assert (await anna.post("/my/products", json=body)).status_code == 413


async def test_errors_have_one_format(buyer, monkeypatch):
    unknown = await buyer.get("/nothing")
    assert unknown.headers["content-type"] == "application/problem+json"
    assert unknown.json()["code"] == "not_found"

    def fail(error):
        def broken(*_):
            raise error

        return broken

    monkeypatch.setattr(catalog, "products", fail(RuntimeError("secret detail")))
    broken = await buyer.get("/products")
    assert (broken.status_code, broken.json()["code"]) == (500, "server_error")
    assert "secret" not in broken.text
    starting, closed = Exception("starting up"), Exception("closed while connecting")
    starting.sqlstate, closed.sqlstate = "57P03", "08003"
    for away in (
        OperationalError("SELECT 1", {}, starting),
        OperationalError("SELECT 1", {}, closed),
        OperationalError("SELECT 1", {}, Exception(), connection_invalidated=True),
        ConnectionRefusedError(),
    ):
        monkeypatch.setattr(catalog, "products", fail(away))
        answer = await buyer.get("/products")
        assert (answer.status_code, answer.headers["retry-after"]) == (503, "2")


async def test_guessing_passwords_is_slow(limits, new_client):
    body = {"email": "anna@example.com", "password": "guess"}
    answers = [await new_client().post("/sessions", json=body) for _ in range(11)]
    assert [answer.status_code for answer in answers] == [401] * 10 + [429]
    assert int(answers[-1].headers["retry-after"]) > 800


async def test_without_redis_there_are_no_limits(limits, buyer, monkeypatch):
    def broken(**_):
        raise RedisDown

    monkeypatch.setattr(ratelimit.redis, "pipeline", broken)
    assert (await buyer.get("/products")).status_code == 200


@pytest.mark.parametrize(
    ("settings", "missing"),
    [
        ({"payment_provider": "stripe", "stripe_secret_key": "x"}, "STRIPE_WEBHOOK_SECRET"),
        ({"payment_provider": "razorpay", "razorpay_key_id": "x"}, "RAZORPAY_KEY_SECRET"),
        ({"storage_provider": "s3"}, "S3_BUCKET"),
        ({"email_provider": "sendgrid"}, "SENDGRID_API_KEY"),
        ({"environment": "production"}, "SECRET_KEY"),
        ({"environment": "production", "secret_key": "short"}, "SECRET_KEY"),
        ({"environment": "production", "secret_key": SECRET}, "PAYMENT_PROVIDER"),
    ],
)
def test_incomplete_settings_stop_the_start(settings, missing):
    with pytest.raises(ValidationError, match=missing):
        Settings(**settings)


async def test_production(monkeypatch):
    """Everything that is only for development is gone, and the settings choose the providers."""
    settings = Settings(
        environment="production",
        secret_key=SECRET,
        payment_provider="stripe",
        stripe_secret_key="sk",
        stripe_webhook_secret="wh",
        razorpay_key_id="rzp",
        razorpay_key_secret="s",
        razorpay_webhook_secret="s",
        storage_provider="s3",
        s3_bucket="my-files",
        s3_region="eu-central-1",
        s3_access_key_id="id",
        s3_secret_access_key="key",
        email_provider="sendgrid",
        sendgrid_api_key="SG",
    )
    chosen = (providers.payment_providers, providers.file_storage, providers.email_sender)
    for choice in chosen:
        choice.cache_clear()
    monkeypatch.setattr(providers, "get_settings", lambda: settings)
    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    try:
        app = create_app()
        assert list(providers.payment_providers()) == ["stripe", "razorpay"]
        assert type(providers.email_sender()).__name__ == "SendGrid"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            for path in ("/docs", "/openapi.json", "/demo/x", "/files/x?expires=1"):
                assert (await client.get(path)).status_code == 404, path
            policy = (await client.get("/")).headers["content-security-policy"]
        assert "connect-src 'self' https://my-files.s3.eu-central-1.amazonaws.com;" in policy
    finally:
        for choice in chosen:
            choice.cache_clear()
