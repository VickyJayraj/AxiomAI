from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

MAX_UPLOAD = 25 * 1024 * 1024
MAX_CANONICAL = 128 * 1024 * 1024
REPO = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AXIOM_", env_file=".env", extra="ignore")
    env: str = "development"
    database_url: str = "postgresql://axiom:axiom@127.0.0.1:5432/axiom"
    db_transaction_pooler: bool = False
    allowed_origins: str = "http://localhost:3000,http://127.0.0.1:3000"
    dev_auth: bool = False
    data_dir: Path = Path(".data")
    bucket: str = ""
    clerk_issuer: str = ""
    clerk_publishable_key: str = Field(default="", validation_alias="NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY")
    clerk_jwks_url: str = ""
    clerk_secret_key: str = ""
    clerk_audience: str = ""
    groq_key: SecretStr = SecretStr("")
    groq_model: str = "openai/gpt-oss-20b"
    runner_socket: Path | None = None
    web_dir: Path = REPO / "apps/web/out"
    provider_daily_tokens: int = 400_000
    upload_mib: int = Field(default=25, ge=1, le=MAX_UPLOAD // (1024 * 1024))
    demo_file: Path = REPO / "datasets/retail-v1/retail_sales.csv"

    @property
    def upload_limit(self):
        return self.upload_mib * 1024 * 1024

    @property
    def origins(self):
        return [origin.strip() for origin in self.allowed_origins.split(",") if origin.strip()]

    @model_validator(mode="after")
    def production_contract(self):
        if self.env not in {"development", "test", "production"}:
            raise ValueError("AXIOM_ENV must be development, test or production")
        if self.env == "production":
            if self.dev_auth or not all((
                self.clerk_issuer, self.clerk_secret_key, self.groq_key.get_secret_value(), self.bucket, self.runner_socket,
            )):
                raise ValueError("Production requires Clerk, Groq, S3, and the isolated runner")
            if not self.origins or any(urlparse(origin).scheme != "https" for origin in self.origins):
                raise ValueError("Production browser origins must use HTTPS")
        return self


@lru_cache
def settings():
    return Settings()
