"""Chooses the providers. This is the only place that knows all of them.

To add one, write a class with the methods in `base.py`, create it here, and add it to
`tests/test_providers.py`, which runs the same tests for each.
"""

from functools import lru_cache

from app.config import get_settings
from app.providers.email.base import EmailProvider
from app.providers.email.sendgrid import SendGrid
from app.providers.email.smtp import Smtp
from app.providers.payments.base import PaymentProvider
from app.providers.payments.demo import Demo
from app.providers.payments.razorpay import Razorpay
from app.providers.payments.stripe import Stripe
from app.providers.storage.base import Storage
from app.providers.storage.local import Local
from app.providers.storage.s3 import S3


@lru_cache
def payment_providers() -> dict[str, PaymentProvider]:
    """Every provider that has keys, not only the current one: old purchases need theirs."""
    settings = get_settings()
    found: list[PaymentProvider] = []
    if settings.stripe_secret_key and settings.stripe_webhook_secret:
        found.append(
            Stripe(
                settings.stripe_secret_key.get_secret_value(),
                settings.stripe_webhook_secret.get_secret_value(),
                settings.stripe_api_url,
            )
        )
    if (
        settings.razorpay_key_id
        and settings.razorpay_key_secret
        and settings.razorpay_webhook_secret
    ):
        found.append(
            Razorpay(
                settings.razorpay_key_id,
                settings.razorpay_key_secret.get_secret_value(),
                settings.razorpay_webhook_secret.get_secret_value(),
                settings.razorpay_api_url,
            )
        )
    if not settings.is_production:
        found.append(Demo(settings.secret_key.get_secret_value(), settings.public_url))
    return {provider.name: provider for provider in found}


@lru_cache
def file_storage() -> Storage:
    settings = get_settings()
    if settings.storage_provider == "local":
        secret = settings.secret_key.get_secret_value()
        return Local(settings.storage_folder, secret, settings.public_url)
    secret_key = settings.s3_secret_access_key
    return S3(
        settings.s3_bucket or "",
        settings.s3_region,
        settings.s3_access_key_id,
        secret_key.get_secret_value() if secret_key else None,
        settings.s3_endpoint_url,
        settings.s3_public_url,
    )


@lru_cache
def email_sender() -> EmailProvider:
    settings = get_settings()
    if settings.email_provider == "sendgrid" and settings.sendgrid_api_key:
        return SendGrid(settings.mail_from, settings.sendgrid_api_key.get_secret_value())
    password = settings.smtp_password
    return Smtp(
        settings.mail_from,
        settings.smtp_host,
        settings.smtp_port,
        settings.smtp_username,
        password.get_secret_value() if password else None,
        settings.smtp_starttls,
    )
