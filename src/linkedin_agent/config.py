"""Configuration management using Pydantic settings."""

from cryptography.fernet import Fernet
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    # "production" (the default, so a deploy that forgets to set it is still locked down)
    # or "development" for running locally over plain http.
    app_env: str = "production"

    # LinkedIn OAuth (one LinkedIn developer app for the whole site)
    linkedin_client_id: str = ""
    linkedin_client_secret: str = ""
    linkedin_redirect_uri: str = "http://localhost:8000/oauth/linkedin/callback"
    linkedin_scopes: str = "openid profile email w_member_social"

    # Background polling of every user's feeds
    poll_seconds: int = 1800

    # Database: set DATABASE_URL (e.g. Neon Postgres) in production.
    # Without it, a local SQLite file at DB_PATH is used.
    database_url: str = ""
    db_path: str = "./data/agent.db"

    # Application
    base_url: str = "http://localhost:8000"
    # Signs session cookies. Required. Changing it signs everyone out.
    secret_key: str = ""
    # Fernet key(s) that encrypt users' LinkedIn tokens and AI keys in the database.
    # Required in production. To rotate, put the new key first and keep the old one
    # after a comma until every row has been re-encrypted.
    encryption_key: str = ""
    # Mark cookies Secure. Always on in production; set it locally only if you use https.
    secure_cookies: bool = False

    # AI provider (any OpenAI-compatible endpoint; each user supplies their own key)
    ai_base_url: str = "https://api.groq.com/openai/v1"
    ai_model: str = "openai/gpt-oss-120b"

    # Unsplash API Configuration
    unsplash_access_key: str = ""  # Get from https://unsplash.com/developers

    # Per-user limits, so one account can't exhaust memory, storage or LinkedIn's quota.
    max_feeds_per_user: int = 20
    max_pending_drafts_per_user: int = 50
    max_kept_drafts_per_user: int = 200  # posted/failed history beyond this is pruned

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    @property
    def is_production(self) -> bool:
        return self.app_env.strip().lower() != "development"

    @property
    def cookies_secure(self) -> bool:
        return self.is_production or self.secure_cookies

    def get_scope_list(self) -> list[str]:
        """Parse scopes into a list."""
        return [s.strip() for s in self.linkedin_scopes.split() if s.strip()]

    def encryption_keys(self) -> list[str]:
        return [k.strip() for k in self.encryption_key.split(",") if k.strip()]

    def config_problems(self) -> list[str]:
        """Settings that are missing or unsafe. Any problem stops the app from starting."""
        problems = []
        if not self.secret_key:
            problems.append(
                "SECRET_KEY is not set. Generate one with: "
                "python -c \"import secrets; print(secrets.token_urlsafe(48))\""
            )
        elif self.is_production and len(self.secret_key) < 32:
            problems.append("SECRET_KEY must be at least 32 characters in production.")

        for key in self.encryption_keys():
            try:
                Fernet(key.encode("ascii"))
            except (ValueError, UnicodeEncodeError):
                problems.append(
                    "ENCRYPTION_KEY is not a valid Fernet key. Generate one with: "
                    "python -c \"from cryptography.fernet import Fernet; "
                    "print(Fernet.generate_key().decode())\""
                )
                break
        if self.is_production and not self.encryption_keys():
            problems.append(
                "ENCRYPTION_KEY is not set. It encrypts users' LinkedIn tokens and API keys. "
                "Generate one with: python -c \"from cryptography.fernet import Fernet; "
                "print(Fernet.generate_key().decode())\". "
                "For local development over http, set APP_ENV=development instead."
            )
        return problems


# Global settings instance
settings = Settings()
