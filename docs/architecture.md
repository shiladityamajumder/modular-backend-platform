# Architecture

One application, divided into modules, and two processes: the API answers requests, and the worker runs jobs. Both can have any number of copies. PostgreSQL holds everything that matters. Redis only counts requests for the rate limits.

## Layers

```mermaid
flowchart TD
    purchases --> catalog --> accounts
    purchases --> ledger
    purchases -.-> P[payment provider]
    purchases -.-> E[email provider]
    catalog -.-> S[storage provider]
```

Modules only use the ones below them. For the outside world they use an interface, drawn as a dotted line, and do not know who is behind it. [CI checks both](../pyproject.toml) with import-linter, so this drawing stays true.

[`app/providers/__init__.py`](../app/providers/__init__.py) is the only file that knows every provider. It reads the settings and creates them.

## What a provider has to do

| Interface | Methods | Providers |
|---|---|---|
| [Payments](../app/providers/payments/base.py) | create a checkout, check it, refund, check the refund, read a webhook | demo, Stripe, Razorpay |
| [Storage](../app/providers/storage/base.py) | give an upload address, a size, a download address, delete | local folder, S3 |
| [Email](../app/providers/email/base.py) | send | SMTP, SendGrid |

The interfaces promise more than their methods show. For example, creating the checkout for the same order twice must give the same page, even if the first answer got lost. Stripe has idempotency keys for that. Razorpay has none for payment links, but refuses to use a reference twice, so its adapter then looks for the link that already exists. The rest of the application never notices the difference.

[`tests/test_providers.py`](../tests/test_providers.py) describes these promises, and every provider has to pass the same tests.

### Changing the payment provider

`PAYMENT_PROVIDER` only decides about new purchases. Each purchase remembers who has its money, and refunds, webhooks and checks go there. So keep the keys of the old provider until its last purchase can no longer be refunded.

## The life of a purchase

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> paid: money arrived
    pending --> expired: cancelled, or two hours passed
    expired --> paid: money arrived late
    pending --> review: wrong amount
    expired --> review: wrong amount
    paid --> refunding: the seller asks
    refunding --> refunded
    refunding --> paid: refund failed
    paid --> refunded: refunded on the provider's website
```

One function, [`apply`](../app/modules/purchases/service.py), makes every change that comes from a provider. It does not matter whether we learned about it from a webhook, by asking, or from the answer to a refund. It locks the purchase, looks at the state, and then either changes it or does nothing. That makes repeated, late and reordered messages harmless.

The new state, the ledger entries and the job that sends the email are saved in one transaction.

### No transaction waits for a provider

A purchase is saved before the provider hears of it. If the process dies afterwards, the buyer sends the same request again and continues with the same purchase. No database connection is occupied while a slow provider answers.

### If no webhook comes

The worker asks the provider about purchases that have been open for five minutes (`CHECK_AFTER_SECONDS`), and then less and less often: always after another tenth of their age. The metric `payment_events_total{source="check"}` counts what was found this way. If it grows, your webhooks do not arrive.

### Refunds

Payment companies repeat their first answer for the same idempotency key, even if it was a failure. So all attempts of one job share a key, and a new request by the seller gets a new one. Jobs try for about 13 hours, because Stripe may forget keys after 24.

## The ledger

Every sale is written as amounts that add up to zero:

| Account | Sale of $10.00 | Refund |
|---|---|---|
| `provider:stripe` | +10.00 | −10.00 |
| `seller:…` | −9.00 | +9.00 |
| `platform:fees` | −1.00 | +1.00 |

A balance is always the sum of the entries and is stored nowhere else, so it cannot disagree with them. Triggers in the [migration](../migrations/versions/0001_initial.py) refuse transactions that do not add up, and any change to old ones. A mistake in the code can therefore stop a sale, but not falsify the books.

## Files

Files go from the browser to the storage and back, not through the application. It only signs addresses that work for a short time, for one file and one size. A new upload replaces the old file only after it has arrived completely. A day later, the worker deletes files that nobody uses.

Downloads are always saved and never shown, so an uploaded web page cannot run in the browser of a buyer.

The link in the email is calculated from the purchase and `SECRET_KEY`. The database contains no list of links that somebody could steal, and sending the email again gives the same link.

## Jobs

[`app/jobs.py`](../app/jobs.py) keeps jobs in PostgreSQL. This way a job is saved together with the change that needs it, which is not possible with a separate queue. Workers take jobs with `SKIP LOCKED`. A job whose worker died becomes due again after three minutes.

A job can run twice, for example if the worker dies between sending an email and writing that down. For money this has no effect. A buyer can receive the same email twice, which is better than not at all.

## What it does not do

- **Paying sellers.** The ledger knows what they are owed. Sending it to them needs their bank details and identity checks, which Stripe Connect or Razorpay Route offer.
- **Taxes and invoices,** and the fees that the payment company keeps. The ledger only knows full prices.
- **Partial refunds.** If somebody makes one on the provider's website, the sale is marked for a person.
- **Confirming the email address of sellers,** and resetting passwords.

Stripe requests are checked against [Stripe's own mock server](https://github.com/stripe/stripe-mock) in CI. Razorpay and SendGrid have nothing like it, so their tests use imitations that follow the documentation. None of the three has been used with a real account yet: make a payment and a refund in their test mode before you go live.
