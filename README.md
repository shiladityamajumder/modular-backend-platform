# Modular backend platform

[![CI](https://github.com/shiladityamajumder/modular-backend-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/shiladityamajumder/modular-backend-platform/actions/workflows/ci.yml)
![Python 3.14](https://img.shields.io/badge/python-3.14-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-async-009688?logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-18-4169E1?logo=postgresql&logoColor=white)
![Coverage](https://img.shields.io/badge/coverage-98%25-brightgreen)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

A platform where people sell files: books, templates, photos. Buyers pay and get a download link, sellers see their balance and can give money back. Payments, storage and email come from **providers that you can exchange with one setting**, without touching the business code.

**The test that matters:** 300 people buy at the same time, while the application, the worker and the database are killed again and again. The payment company fails one request in five, and sends its messages twice, late or never.

```
killed the app
killed the worker
killed the db
killed the app
…
300 buyers: 30 left, 180 bought, 90 got their money back.
Meanwhile: 11 kills, 94 repeated requests.
  the payment company holds   3598.20
  our ledger says             3598.20
  second payments or refunds  0
  buyers without their file   0
  changes without a webhook   53, found by asking
  emails that came twice      1
Correct: every cent and every file is where it belongs.
```

[This test](docker/test/chaos.py) runs on GitHub for every change.

![The shop with three products](docs/images/shop.png)

## Try it

You need Docker, and no account anywhere.

```bash
git clone https://github.com/shiladityamajumder/modular-backend-platform.git
cd modular-backend-platform
docker compose up --build
```

| | |
|---|---|
| Shop | http://localhost:8000 |
| Sell | Log in with `seller@example.com` and `demo-password` |
| Emails, with the download links | http://localhost:8025 |
| API documentation | http://localhost:8000/docs |

If a port is taken, set another one, as in [.env.example](.env.example).

## Exchangeable providers

| | Try it with | Use it with |
|---|---|---|
| **Payments** | a demo with its own payment page | Stripe, Razorpay |
| **Files** | a folder | Amazon S3 and compatible services |
| **Email** | Mailpit | any SMTP server, SendGrid |

- **One contract for all.** Every provider passes [the same tests](tests/test_providers.py): lost answers, repeated requests, forged webhooks, outages, failed refunds.
- **Changing is safe with money in flight.** Each purchase remembers which company has its money. After a move from Stripe to Razorpay, old purchases are still refunded through Stripe.
- **The modules cannot cheat.** [CI refuses](pyproject.toml) any import of a concrete provider in business code.

## How a purchase works

```mermaid
sequenceDiagram
    actor Buyer
    participant API
    participant DB as PostgreSQL
    participant Pay as Payment provider
    participant Worker
    Buyer->>API: buy
    API->>DB: save the purchase
    API->>Pay: create a payment page
    API-->>Buyer: go there
    Buyer->>Pay: pay
    Pay->>API: webhook: paid
    API->>DB: paid + ledger + email job, in one transaction
    Worker->>DB: take the job
    Worker->>Buyer: email with the download link
```

Each of these steps can fail or happen twice:

| What goes wrong | What happens |
|---|---|
| The buyer clicks twice, or repeats after an error | An `Idempotency-Key` leads to the same purchase and the same payment page |
| The payment company does the work, but its answer gets lost | The repeated request has the same key, so it finds the first result |
| A webhook arrives ten times, or in the wrong order | The purchase is locked, and only changes if its state allows it |
| A webhook never arrives | The worker asks the payment company |
| Somebody forges a webhook, or sends an old one again | The signature and its time are checked |
| The amount is not the price | Nothing is delivered, and a person has to look |
| The money arrives after the purchase has expired | It counts, and the buyer gets the file |
| The process dies in the middle | Everything that belongs together is saved together, or not at all |
| Somebody refunds on the website of the payment company | The ledger follows, and the download stops working |

## The ledger

![The seller's page with balance, products and sales](docs/images/seller.png)

The balance is not a number that somebody updates. It is the sum of a double-entry ledger, in which every sale and refund adds up to zero. PostgreSQL itself refuses entries that do not add up, and any change to old ones, even if the code has a mistake.

## Structure

```
app/
├── modules/
│   ├── accounts/     sellers and their sessions
│   ├── catalog/      products and files
│   ├── ledger/       double-entry bookkeeping
│   └── purchases/    buying, webhooks, refunds, downloads
├── providers/
│   ├── payments/     base, demo, stripe, razorpay
│   ├── storage/      base, local, s3
│   └── email/        base, smtp, sendgrid
├── jobs.py           a job queue in PostgreSQL
├── worker.py         runs the jobs
└── …                 settings, database, errors, logs, metrics, limits
web/                  the page, without a framework or a build step
```

## Also included

- **Security:** Argon2 passwords, sessions that end on the server, `HttpOnly` cookies, a strict content security policy, rate limits, and containers without root and with a read-only file system.
- **Files:** uploads and downloads go directly to the storage, with signed addresses for one file and one size.
- **Operation:** automatic HTTPS, migrations before each start, health checks, structured logs, Prometheus metrics, and [what to do when something fails](docs/deployment.md#monitoring).
- **Quality:** strict types, generated requests for every endpoint, and requests to Stripe checked against [Stripe's own mock server](https://github.com/stripe/stripe-mock).

## Problems I found on the way

| Problem | Solution |
|---|---|
| While the database was restarting, some requests got "server error" instead of "try again", because PostgreSQL has several codes for being away | All of them are recognised. The chaos test found this, and now fails if it happens again |
| After an outage, lost webhooks were found too slowly: 20 every 15 seconds | The worker now continues until none is left |
| A failed bank transfer would have left a purchase open forever, because Stripe only reports it in a message that I had ignored | The purchase expires, with a test |
| Alembic silently left out a foreign key between two tables that need each other | Added by hand, and `alembic check` runs in CI |
| The script for the example data said "already there" when it had really failed | It only accepts the case it expects, and has a test |

## Limits

Sellers are not paid out automatically, and taxes and partial refunds are not covered. Stripe, Razorpay and SendGrid have not been used with real accounts yet, so try their test mode before you go live. [More about this](docs/architecture.md#what-it-does-not-do).

## Guides

| Guide | Contents |
|---|---|
| [Architecture](docs/architecture.md) | Why it is built this way |
| [Development](docs/development.md) | Daily commands, tests, adding a provider or a module |
| [Configuration](docs/configuration.md) | Every setting, and how to set up Stripe, Razorpay and S3 |
| [Deployment](docs/deployment.md) | A server, backups, monitoring, and what to do when something fails |

## Author

**Shiladitya Majumder**: [LinkedIn](https://www.linkedin.com/in/shiladitya-majumder/) · [Medium](https://shiladityamajumder.medium.com/) · [GitHub](https://github.com/shiladityamajumder) · [Email](mailto:shiladityamajumder07@gmail.com)

## License

[MIT](LICENSE) © [Shiladitya Majumder](https://github.com/shiladityamajumder)
