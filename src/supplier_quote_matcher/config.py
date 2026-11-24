"""Application settings, read from environment variables and, in development, from .env."""

from pydantic import SecretStr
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


def get_settings() -> Settings:
    return Settings()
