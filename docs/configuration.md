# Configuration

Settings are environment variables, or lines in a `.env` file. Development needs none. If something is missing or unsafe in production, the application refuses to start and says what.

## General

| Setting | Default | Meaning |
|---|---|---|
| `ENVIRONMENT` | `development` | `production` in the production image. It hides `/docs` and the demo payments, and needs safe settings |
| `PUBLIC_URL` | `http://localhost:8000` | The address of the shop, for links in emails |
| `SECRET_KEY` | only for development | Signs download links. If you change it, old links stop working, and sellers can send new ones |
| `CURRENCY` | `usd` | For new products |
| `FEE_PERCENT` | `10` | What the platform keeps of each sale |
| `CHECK_AFTER_SECONDS` | `300` | When to ask about a payment if no webhook came |
| `MAX_FILE_BYTES` | `500000000` | The largest file that sellers can upload |
| `MAX_BODY_BYTES` | `1000000` | The largest other request. Caddy has its own limit |
| `RATE_LIMITS` | `true` | Limits for each client |
| `LOG_LEVEL` | `INFO` | |
| `DATABASE_URL` | local | `postgresql+asyncpg://user:password@host:5432/name` |
| `DB_POOL_SIZE` | `10` | Connections for each process |
| `REDIS_URL` | local | |
| `WORKER_CONCURRENCY` | `4` | Jobs that one worker runs at the same time |

## Payments

`PAYMENT_PROVIDER` is `demo`, `stripe` or `razorpay`. You can have keys for several, see [Changing the payment provider](architecture.md#changing-the-payment-provider).

### Stripe

| Setting | Where to find it |
|---|---|
| `STRIPE_SECRET_KEY` | Developers → API keys |
| `STRIPE_WEBHOOK_SECRET` | Developers → Webhooks, after adding the address below |

Add `https://your-domain/api/v1/webhooks/stripe` with these events: `checkout.session.completed`, `checkout.session.async_payment_succeeded`, `checkout.session.async_payment_failed`, `checkout.session.expired`, `refund.created`, `refund.updated`, `refund.failed`.

To receive them on your own computer, use the Stripe CLI:

```bash
stripe listen --forward-to localhost:8000/api/v1/webhooks/stripe
```

### Razorpay

| Setting | Where to find it |
|---|---|
| `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET` | Account & Settings → API keys |
| `RAZORPAY_WEBHOOK_SECRET` | You choose it when you add the webhook |

Add `https://your-domain/api/v1/webhooks/razorpay` with these events: `payment_link.paid`, `payment_link.expired`, `payment_link.cancelled`, `refund.processed`, `refund.failed`. Set `CURRENCY=inr`, unless your account can take other currencies.

## Files

`STORAGE_PROVIDER` is `local` or `s3`.

| Setting | Default | Meaning |
|---|---|---|
| `STORAGE_FOLDER` | `files` | For `local`. The API and the worker need the same folder |
| `S3_BUCKET`, `S3_REGION` | `us-east-1` | |
| `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` | | Leave them out on Amazon servers that have a role |
| `S3_ENDPOINT_URL` | Amazon | For other services that work like S3 |
| `S3_PUBLIC_URL` | the same | If browsers reach the storage at a different address than the application |

Keep the bucket private. The key needs `s3:GetObject`, `s3:PutObject` and `s3:DeleteObject` for its files, and `s3:ListBucket`, without which S3 does not say whether a file is missing. Browsers upload directly, so the bucket has to allow your site:

```json
[{
  "AllowedOrigins": ["https://your-domain"],
  "AllowedMethods": ["PUT"],
  "AllowedHeaders": ["*"]
}]
```

## Email

`EMAIL_PROVIDER` is `smtp` or `sendgrid`, and `MAIL_FROM` is the sender.

| Setting | Default |
|---|---|
| `SMTP_HOST`, `SMTP_PORT` | `localhost`, `1025` |
| `SMTP_USERNAME`, `SMTP_PASSWORD` | |
| `SMTP_STARTTLS` | `false`. Set it to `true` for port 587 |
| `SENDGRID_API_KEY` | |
