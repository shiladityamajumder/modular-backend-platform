# Deployment

`compose.prod.yaml` runs everything on one server: Caddy, the API, a worker, PostgreSQL and Redis.

1. Point the DNS of your domain at the server, and open ports 80 and 443.
2. Copy `.env.example` to `.env` and fill it in. [Configuration](configuration.md) explains where to find the keys.
3. Start it:

   ```bash
   docker compose -f compose.prod.yaml up --build -d
   ```

Caddy gets a certificate on the first start. To deploy a new version, pull the code and run the same command. Migrations run before the new version starts. Requests fail for a few seconds while the containers are replaced, and webhooks that arrive then are sent again.

### Before real buyers arrive

- [ ] With the test keys of your payment provider, buy something and refund it.
- [ ] Do it again with `CHECK_AFTER_SECONDS=30` and the webhook switched off. The purchase must still be paid after a minute.
- [ ] Set up backups, and restore one to prove that it works.
- [ ] Get told about the alerts below.

## Other platforms

The image runs on any container platform:

| Process | Command | Copies |
|---|---|---|
| API | the image's default, port 8000 | any number |
| Worker | `python -m app.worker` | any number |
| Migrations | `alembic upgrade head` | once per release, before the others |

With more than one server, keep files in S3. The proxy in front must replace `X-Forwarded-For`, and keep `/health/` and `/metrics` private.

## Backups

```bash
docker compose -f compose.prod.yaml exec -T db pg_dump -U app -Fc app > backup.dump
docker compose -f compose.prod.yaml exec -T db pg_restore -U app -d app --clean --if-exists < backup.dump
```

With local storage, also back up the volume `files`. Redis holds nothing that needs a backup.

After restoring an old backup, purchases made since then are missing, while the payment company still has the money. Compare its list of payments with yours.

## Monitoring

| Address | Purpose |
|---|---|
| `/health/live` on port 8000 | The process responds. Restart it if this fails |
| `/health/ready` on port 8000 | The database responds. Stop sending requests if this fails |
| `/metrics` on port 8000, and on port 9000 of the worker | Prometheus metrics |

Alerts worth having:

| When | What it means |
|---|---|
| `purchases_to_review_total` grows | A wrong amount, a partial refund, or a refund that came back. Search the logs for `purchase_needs_review` |
| `jobs_given_up > 0` | A job failed for 13 hours. See below |
| `jobs_oldest_waiting_seconds > 300` | No worker is running, or not enough |
| `payment_events_total{source="check"}` grows quickly | Webhooks do not arrive. Purchases still work, but later |
| Many `http_request_seconds_count{status="503"}` | The database or the payment provider is away |

### Jobs that gave up

They stay in the table `jobs`, with the kind of error. Solve the cause, and start them again:

```sql
UPDATE jobs SET failed_at = NULL, attempts = 0, run_at = now() WHERE failed_at IS NOT NULL;
```

For a `refund` job, look at the payment on the provider's website first. After 24 hours, a company may have forgotten the idempotency key. A second full refund of the same payment is refused in any case.
