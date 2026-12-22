"""Settings, read from environment variables of the same name."""

from pydantic import Field, HttpUrl, SecretStr
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    database_url: str
    redis_url: str
    webhook_secret: SecretStr = Field(min_length=16)
    receiver_url: HttpUrl

    signature_tolerance_seconds: int = 300
    max_body_bytes: int = 64 * 1024

    receiver_timeout_seconds: int = 10
    # Must be well above the timeout. A lease that ends during a normal call causes a second send.
    lease_seconds: int = 60

    retry_base_seconds: int = 5
    retry_max_seconds: int = 600
    retry_window_seconds: int = 24 * 60 * 60
    sweep_interval_seconds: int = 5


settings = Settings()
