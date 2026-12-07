"""
config.py — Pydantic Settings loaded from environment variables / .env file.
All modules import the `settings` singleton; never read os.getenv directly.
"""

import os
from typing import List, Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── MySQL ─────────────────────────────────────────────────────────────
    db_host:     str = Field(default="localhost")
    db_port:     int = Field(default=3306)
    db_user:     str = Field(default="root")
    db_password: str = Field(default="")
    db_name:     str = Field(default="whatsapp_notices")

    # ── Storage ───────────────────────────────────────────────────────────
    # In Docker the bind-mount is /app/uploads; locally it's ./uploads
    upload_dir: str = Field(default="uploads")

    # ── CORS ──────────────────────────────────────────────────────────────
    # Comma-separated origins.  Empty → allow all (dev only).
    allowed_origins: str = Field(default="http://localhost:3000,http://localhost:5173,http://localhost:8443")

    # ── Auth tokens (optional — enforced only when non-empty) ─────────────
    bot_token:  str = Field(default="")   # X-Bot-Token header
    admin_key:  str = Field(default="")   # X-Admin-Key header

    # ── Misc ──────────────────────────────────────────────────────────────
    app_env: str = Field(default="development")

    @property
    def cors_origins(self) -> List[str]:
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]

    @property
    def upload_dir_abs(self) -> str:
        """Absolute path to the uploads directory."""
        p = self.upload_dir
        if not os.path.isabs(p):
            # Resolve relative to the directory two levels above this file
            # (i.e. the project root when running locally, or /app when in Docker)
            base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            p = os.path.join(base, p)
        os.makedirs(p, exist_ok=True)
        return p


settings = Settings()
