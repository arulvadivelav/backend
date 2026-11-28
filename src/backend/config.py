from functools import lru_cache
from pathlib import Path
from typing import Self
from uuid import UUID

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    app_env: str = "development"
    database_url: str = (
        "postgresql+asyncpg://postgres:1103@localhost:5432/easy_company"
    )
    redis_url: str = "redis://localhost:6379/0"
    demo_token: str = "local-demo-token-change-before-use"
    auth_secret: str = "local-owner-auth-secret-change-before-use"
    demo_business_id: UUID = UUID("6ce80e93-396b-4c8b-9b82-ae2d40408151")
    demo_business_name: str = "Easy Company Demo"
    pdf_storage_path: Path = Path("var/pdfs")
    pdf_font_path: Path | None = None
    cache_ttl_seconds: int = 30
    cors_origins: list[str] = ["http://localhost:8081", "http://127.0.0.1:8081"]
    max_pdf_bytes: int = 15 * 1024 * 1024

    @model_validator(mode="after")
    def validate_production_credentials(self) -> Self:
        placeholders = {
            "local-demo-token-change-before-use",
            "local-owner-auth-secret-change-before-use",
        }
        if self.app_env.lower() == "production":
            if self.demo_token in placeholders or self.auth_secret in placeholders:
                raise ValueError("Set unique authentication secrets before using production mode.")
            if "local_only_change_me" in self.database_url:
                raise ValueError(
                    "Set production database credentials before using production mode."
                )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
