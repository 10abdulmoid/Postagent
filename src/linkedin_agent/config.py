"""Configuration management using Pydantic settings."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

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
    # Signs session cookies and encrypts users' stored API keys. Required.
    # Changing it logs everyone out and makes saved API keys unreadable.
    secret_key: str = ""
    # Set true when served over HTTPS so cookies are marked Secure.
    secure_cookies: bool = False

    # AI provider (any OpenAI-compatible endpoint; each user supplies their own key)
    ai_base_url: str = "https://api.groq.com/openai/v1"
    ai_model: str = "llama-3.3-70b-versatile"

    # Unsplash API Configuration
    unsplash_access_key: str = ""  # Get from https://unsplash.com/developers

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    def get_scope_list(self) -> list[str]:
        """Parse scopes into a list."""
        return [s.strip() for s in self.linkedin_scopes.split() if s.strip()]


# Global settings instance
settings = Settings()
