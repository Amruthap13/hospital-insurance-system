from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict
import secrets

MIN_JWT_SECRET_LENGTH = 32
_EPHEMERAL_TEST_SECRET = secrets.token_urlsafe(32)


class Settings(BaseSettings):
    app_env: str = "development"
    log_level: str = "INFO"
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    database_url: str = "postgresql+psycopg://health_app:change-this-local-password@localhost:5432/health_insurance"
    backend_cors_origins: str = "http://localhost:5173"
    jwt_secret_key: str = ""
    access_token_expire_minutes: int = 30
    activation_token_expire_hours: int = 24
    storage_dir: str = "storage"
    document_max_upload_bytes: int = 10 * 1024 * 1024
    document_processing_poll_seconds: float = 2.0
    document_processing_max_attempts: int = 3
    # A job left PROCESSING longer than this (its worker stopped mid-job) is claimed again.
    document_processing_lease_seconds: int = 600
    ollama_base_url: str = "http://ollama:11434"
    ollama_chat_model: str = "qwen2.5:7b"
    ollama_embedding_model: str = "nomic-embed-text"
    embedding_dimensions: int = 768
    knowledge_chunk_size: int = 900
    knowledge_chunk_overlap: int = 120
    knowledge_min_similarity: float = 0.35
    agent_max_node_attempts: int = 3
    agent_retry_backoff_seconds: float = 0.5
    # Login throttling (Phase 10): failed sign-ins within the window, per account and per client address.
    login_max_failures_per_account: int = 5
    login_max_failures_per_ip: int = 30
    login_failure_window_minutes: int = 15

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore", case_sensitive=False)

    def jwt_signing_key(self) -> str:
        """The HS256 secret. Outside APP_ENV=test it must be configured and long enough.

        A per-process random fallback would silently invalidate every token on restart and
        differ between API replicas, so it is only allowed for the test environment.
        """
        key = self.jwt_secret_key.strip()
        if len(key) >= MIN_JWT_SECRET_LENGTH:
            return key
        if self.app_env == "test":
            return key or _EPHEMERAL_TEST_SECRET
        raise RuntimeError(f"JWT_SECRET_KEY must be set to a stable random value of at least {MIN_JWT_SECRET_LENGTH} characters "
                           "(generate one with: python -c \"import secrets; print(secrets.token_urlsafe(48))\")")

    def validate_for_startup(self) -> None:
        """Refuse unsafe production configuration instead of starting with it."""
        self.jwt_signing_key()
        if not self.is_production:
            return
        origins = self.backend_cors_origins if isinstance(self.backend_cors_origins, list) else self.parse_cors_origins(self.backend_cors_origins)
        if not origins or "*" in origins:
            raise RuntimeError("BACKEND_CORS_ORIGINS must list the explicit HTTPS origins of the frontend in production (no '*')")
        if "change-this" in self.database_url:
            raise RuntimeError("DATABASE_URL still uses the example password; set a strong POSTGRES_PASSWORD for production")

    @classmethod
    def parse_cors_origins(cls, value: str | list[str]) -> list[str]:
        if isinstance(value, list):
            return value
        return [origin.strip() for origin in value.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.backend_cors_origins = Settings.parse_cors_origins(settings.backend_cors_origins)
    return settings
