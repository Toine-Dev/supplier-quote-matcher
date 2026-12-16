"""Application settings, read from environment variables and, in development, from .env."""

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
    )

    openai_api_key: SecretStr
    chat_model: str = "openai:gpt-4.1-mini"
    embedding_model: str = "text-embedding-3-small"
    postgres_user: str = "sqm"
    postgres_password: SecretStr
    postgres_db: str = "sqm"
    postgres_host: str = "localhost"
    postgres_port: int = 5432


class ApiSettings(Settings):
    """Settings only the API needs. A subclass, so the batch scripts, which call
    Settings(), do not require an API key."""

    api_key: SecretStr  # required: the API refuses to start without it
    api_allow_paid: bool = False  # paid extraction/embedding calls are refused
    max_upload_mb: int = Field(default=5, gt=0)


def get_settings() -> Settings:
    return Settings()
