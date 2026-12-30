# Development

`docker compose up --build` starts everything, and the API reloads when you change code. Restart the worker after changing a job: `docker compose restart worker`.

## Without Docker for the app

You need [uv](https://docs.astral.sh/uv/) 0.14. It installs Python 3.14 by itself.

```bash
docker compose up -d db redis mail
uv sync
uv run alembic upgrade head
uv run python -m app.seed            # a seller and three products
uv run uvicorn --factory app.main:create_app --reload
uv run python -m app.worker          # in another terminal
```

## Checks

```bash
docker compose --profile test up -d --wait db redis mail stripe s3
export TEST_STRIPE_URL=http://127.0.0.1:12111 TEST_S3_URL=http://127.0.0.1:7070 TEST_MAIL_URL=http://127.0.0.1:8025

uv run pytest -n auto                # in parallel
uv run ruff format . && uv run ruff check --fix .
uv run mypy
uv run lint-imports                  # the layers, see architecture.md
uv run pre-commit install            # run the fast ones before each commit
```

Tests use real servers, because locks, constraints and signatures are what they test. Each test process creates its own database, and your data stays untouched. Without the `TEST_…` addresses, the tests that need those servers are skipped.

`FUZZ_EXAMPLES=500 uv run pytest tests/test_schema.py` sends many more generated requests.

### The chaos test

It starts the production stack with throwaway data, so ports 80 and 443 must be free.

```bash
docker compose --env-file docker/test/test.env up --build -d
python docker/test/chaos.py
docker compose --env-file docker/test/test.env down -v
```

## Add a payment provider

1. Write a class with the methods in [`base.py`](../app/providers/payments/base.py). [`razorpay.py`](../app/providers/payments/razorpay.py) is a good example.
2. Add its keys to [`config.py`](../app/config.py), and create it in [`providers/__init__.py`](../app/providers/__init__.py).
3. Write a small imitation of the company in [`tests/fakes.py`](../tests/fakes.py), add it to the `company` list in [`test_providers.py`](../tests/test_providers.py), and run the tests. They cover lost answers, repeated requests, forged webhooks, outages and failed refunds.

No module needs to change. Storage and email work the same way.

## Add a module

Create a folder in `app/modules` and add it to the layers in [`pyproject.toml`](../pyproject.toml). These files are found automatically:

| File | Contents |
|---|---|
| `api.py` | A `router` |
| `models.py` | Tables. Then run `uv run alembic revision --autogenerate -m "…"`, and read the result |
| `jobs.py` | Functions with `@job("name")`. Start one with `enqueue(db, "name", …)` |

`api.py` knows HTTP, and `service.py` knows the rules. Services raise [`Problem`](../app/errors.py) for failures that a client can cause.
