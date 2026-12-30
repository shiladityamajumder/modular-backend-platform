"""Settings, read from environment variables or a local `.env` file."""

from functools import lru_cache
from pathlib import Path
from typing import Literal, Self

from pydantic import EmailStr, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_PUBLIC_SECRET = "public-secret-for-development-only"  # noqa: S105


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_ignore_empty=True, extra="ignore", frozen=True
    )

    environment: Literal["development", "test", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    public_url: str = "http://localhost:8000"
    secret_key: SecretStr = SecretStr(_PUBLIC_SECRET)

    database_url: str = "postgresql+asyncpg://app:app@localhost:5432/app"
    db_pool_size: int = Field(default=10, ge=1)
    redis_url: str = "redis://localhost:6379/0"
    rate_limits: bool = True
    max_body_bytes: int = Field(default=1_000_000, ge=1)
    max_file_bytes: int = Field(default=500_000_000, ge=1)
    worker_concurrency: int = Field(default=4, ge=1)

    currency: str = Field(default="usd", pattern=r"^[a-z]{3}$")
    check_after_seconds: int = Field(
        default=300, ge=1, description="When to ask about a payment if no webhook came"
    )
    fee_percent: int = Field(default=10, ge=0, le=100, description="What the platform keeps")

    # For new purchases. Those made with another provider keep using it, for example for refunds,
    # as long as its keys are set.
    payment_provider: Literal["demo", "stripe", "razorpay"] = "demo"
    stripe_secret_key: SecretStr | None = None
    stripe_webhook_secret: SecretStr | None = None
    stripe_api_url: str = "https://api.stripe.com"
    razorpay_key_id: str | None = None
    razorpay_key_secret: SecretStr | None = None
    razorpay_webhook_secret: SecretStr | None = None
    razorpay_api_url: str = "https://api.razorpay.com"

    storage_provider: Literal["local", "s3"] = "local"
    storage_folder: Path = Path("files")
    s3_bucket: str | None = None
    s3_region: str = "us-east-1"
    s3_access_key_id: str | None = None
    s3_secret_access_key: SecretStr | None = None
    s3_endpoint_url: str | None = None  # empty for Amazon
    s3_public_url: str | None = None  # if browsers reach the storage at another address

    email_provider: Literal["smtp", "sendgrid"] = "smtp"
    mail_from: EmailStr = "shop@example.com"
    smtp_host: str = "localhost"
    smtp_port: int = 1025
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_starttls: bool = False
    sendgrid_api_key: SecretStr | None = None

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def stripe_ready(self) -> bool:
        return bool(self.stripe_secret_key and self.stripe_webhook_secret)

    @property
    def razorpay_ready(self) -> bool:
        return bool(
            self.razorpay_key_id and self.razorpay_key_secret and self.razorpay_webhook_secret
        )

    @model_validator(mode="after")
    def _is_complete(self) -> Self:
        problems = []
        if self.payment_provider == "stripe" and not self.stripe_ready:
            problems.append("STRIPE_SECRET_KEY and STRIPE_WEBHOOK_SECRET")
        if self.payment_provider == "razorpay" and not self.razorpay_ready:
            problems.append("RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET and RAZORPAY_WEBHOOK_SECRET")
        if self.storage_provider == "s3" and not self.s3_bucket:
            problems.append("S3_BUCKET")
        if self.email_provider == "sendgrid" and not self.sendgrid_api_key:
            problems.append("SENDGRID_API_KEY")
        if self.is_production:
            secret = self.secret_key.get_secret_value()
            if secret == _PUBLIC_SECRET or len(secret) < 32:
                problems.append("SECRET_KEY, with at least 32 random characters")
            if self.payment_provider == "demo":
                problems.append("PAYMENT_PROVIDER, because `demo` accepts payments without money")
        if problems:
            raise ValueError(f"Please set {'; '.join(problems)}.")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
