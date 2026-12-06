from pathlib import Path

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    app_name: str = "Context Trust Layer"
    app_env: str = "development"
    secret_key: str = "context-trust-master-encryption-secret-key-32b"
    credential_encryption_key: str | None = None

    postgres_server: str = "127.0.0.1"
    postgres_user: str = "context_user"
    postgres_password: str = "context_password"
    postgres_db: str = "context_trust"
    postgres_port: int = 5433

    database_url: str | None = None

    # LLM Settings
    llm_provider: str = "mock"  # "mock", "openai", "openrouter", "gemini", "ollama"
    openai_api_key: str | None = None
    openai_base_url: str | None = None
    openai_model: str = "gpt-4o-mini"
    openai_embedding_model: str = "text-embedding-3-small"
    gemini_api_key: str | None = None

    # OpenRouter / Ox Alpha (Z.ai GLM-5.3-Flash) Settings
    openrouter_api_key: str | None = None
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_model: str = "z-ai/glm-5.3-flash"  # Supports "z-ai/glm-5.3-flash" or "stealth/ox-alpha"
    openrouter_embedding_model: str = "text-embedding-3-small"

    # Ollama Settings (local LLM via Ollama)
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5:7b"
    embedding_provider: str | None = None
    ollama_embedding_model: str = "nomic-embed-text"
    ollama_timeout: int = 120  # seconds to wait for Ollama completions
    ollama_temperature: float = 0.0
    ollama_num_ctx: int = 8192
    enable_llm_wording_refinement: bool = False
    enable_query_rewrite: str = "auto"
    enable_adaptive_composition: bool = True
    enable_canned_policy_templates: bool = False
    enable_evidence_reader: bool = False
    enable_strict_answerability: bool = True
    enable_user_scoped_retrieval: bool = False
    enable_claim_structure_v2: bool = False
    embedding_batch_size: int = 32
    embedding_request_timeout_seconds: int = 10
    max_embedding_backfill_per_request: int = 64
    extraction_concurrency: int | None = None
    extraction_unit_timeout_seconds: float = 45.0
    enable_async_ingestion: bool = True
    ingestion_worker_poll_interval_seconds: float = 1.0
    ingestion_job_max_retries: int = 3
    enable_table_header_readable_claims: bool = False
    enable_extraction_taxonomy_v2: bool = True
    llm_extraction_max_tokens: int = 2048
    openrouter_extraction_concurrency: int = 3
    openrouter_max_in_flight_tokens: int = 50000

    # Hybrid Extraction & Grounding Settings
    extraction_chunk_chars: int = 3000
    extraction_chunk_overlap: int = 200
    extraction_max_concurrency: int = 2
    extraction_require_evidence_match: bool = True
    extraction_require_numeric_grounding: bool = True

    # Trust Engine Defaults
    default_trust_threshold: float = 0.80

    # Enterprise SSO / OIDC Settings
    sso_redirect_uri: str = "http://localhost:4000/auth/callback"
    google_client_id: str | None = None
    google_client_secret: str | None = None
    azure_client_id: str | None = None
    azure_client_secret: str | None = None
    azure_tenant_id: str = "common"
    okta_client_id: str | None = None
    okta_client_secret: str | None = None
    okta_domain: str | None = None

    # Autonomous Conflict Resolution Operational Guardrails
    autonomous_resolution_kill_switch: bool = False
    autonomous_resolution_max_batch_size: int = 50
    autonomous_resolution_default_canary_only: bool = True

    @model_validator(mode="after")
    def assemble_db_connection(self) -> "Settings":
        if not self.database_url:
            self.database_url = f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}@{self.postgres_server}:{self.postgres_port}/{self.postgres_db}"
        elif self.database_url.startswith("postgres://"):
            self.database_url = self.database_url.replace("postgres://", "postgresql+asyncpg://", 1)
        elif self.database_url.startswith("postgresql://"):
            self.database_url = self.database_url.replace("postgresql://", "postgresql+asyncpg://", 1)

        if self.database_url and "sslmode=" in self.database_url:
            self.database_url = self.database_url.replace("sslmode=", "ssl=")

        return self

    model_config = SettingsConfigDict(
        env_file=(PROJECT_ROOT / ".env", Path(__file__).resolve().parents[2] / ".env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()