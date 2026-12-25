from pathlib import Path
import json
import uuid
from typing import Dict, Tuple

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEV_ENV_ALLOWLIST = frozenset({"development", "local", "test"})
DEV_PERMIT_KEYRING_KID = "dev-v1"
DEV_PERMIT_KEYRING_SECRET = "trulin-dev-permit-hmac-secret-v1"


class Settings(BaseSettings):
    app_name: str = "Context Trust Layer"
    app_env: str
    enable_dev_identities: bool = False
    secret_key: str = "context-trust-master-encryption-secret-key-32b"
    credential_encryption_key: str | None = None
    credential_encryption_keys: str | None = Field(
        default=None,
        validation_alias=AliasChoices("CREDENTIAL_ENCRYPTION_KEYS", "TRULIN_CREDENTIAL_ENCRYPTION_KEYS"),
    )
    credential_encryption_active_kid: str = Field(
        default="v1",
        validation_alias=AliasChoices("CREDENTIAL_ENCRYPTION_ACTIVE_KID", "TRULIN_CREDENTIAL_ENCRYPTION_ACTIVE_KID"),
    )
    connector_allow_private_hosts: str | None = Field(
        default=None,
        validation_alias=AliasChoices("CONNECTOR_ALLOW_PRIVATE_HOSTS", "TRULIN_CONNECTOR_ALLOW_PRIVATE_HOSTS"),
    )
    connector_allow_plaintext_db: bool = Field(
        default=False,
        validation_alias=AliasChoices("CONNECTOR_ALLOW_PLAINTEXT_DB", "TRULIN_CONNECTOR_ALLOW_PLAINTEXT_DB"),
    )
    connector_llm_provider: str | None = Field(
        default=None,
        validation_alias=AliasChoices("CONNECTOR_LLM_PROVIDER", "TRULIN_CONNECTOR_LLM_PROVIDER"),
    )
    connector_sync_lease_seconds: int = 300
    connector_sync_max_retries: int = 3
    connector_max_response_bytes: int = 10 * 1024 * 1024  # 10 MiB

    # MCP Permit Keyring (supports JSON {"v1": "..."} or "v1:secret1,v2:secret2", plus single-key fallback)
    mcp_permit_keys: str | None = Field(
        default=None,
        validation_alias=AliasChoices("MCP_PERMIT_KEYS", "TRULIN_MCP_PERMIT_KEYS"),
    )
    mcp_permit_active_kid: str = Field(
        default="v1",
        validation_alias=AliasChoices("MCP_PERMIT_ACTIVE_KID", "TRULIN_MCP_PERMIT_ACTIVE_KID"),
    )
    mcp_permit_secret: str | None = Field(
        default=None,
        validation_alias=AliasChoices("TRULIN_MCP_PERMIT_SECRET", "MCP_PERMIT_SECRET"),
    )
    platform_operator_emails: str | None = Field(
        default=None,
        validation_alias=AliasChoices("PLATFORM_OPERATOR_EMAILS", "TRULIN_PLATFORM_OPERATOR_EMAILS"),
    )
    platform_operator_user_ids: str | None = Field(
        default=None,
        validation_alias=AliasChoices("PLATFORM_OPERATOR_USER_IDS", "TRULIN_PLATFORM_OPERATOR_USER_IDS"),
    )
    cors_origins: str | None = Field(
        default=None,
        validation_alias=AliasChoices("CORS_ORIGINS", "TRULIN_CORS_ORIGINS"),
    )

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
    sso_allowed_redirect_uris: str | None = None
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

        # Validate permit keyring and platform operator UUIDs on startup
        self.get_permit_keyring()
        self.get_platform_operator_user_ids()

        return self

    def is_dev_env(self) -> bool:
        return (self.app_env or "").strip().lower() in DEV_ENV_ALLOWLIST

    def get_platform_operator_emails(self) -> frozenset[str]:
        if not self.platform_operator_emails:
            return frozenset()
        return frozenset(
            e.strip().lower() for e in self.platform_operator_emails.split(",") if e.strip()
        )

    def get_platform_operator_user_ids(self) -> frozenset[str]:
        if not self.platform_operator_user_ids:
            return frozenset()
        result = set()
        for raw in self.platform_operator_user_ids.split(","):
            val = raw.strip()
            if not val:
                continue
            try:
                parsed = uuid.UUID(val)
            except ValueError as exc:
                raise ValueError(f"Invalid UUID in PLATFORM_OPERATOR_USER_IDS: '{val}'") from exc
            result.add(str(parsed).lower())
        return frozenset(result)

    def get_cors_origins(self) -> list[str]:
        if self.cors_origins and self.cors_origins.strip():
            return [o.strip() for o in self.cors_origins.split(",") if o.strip()]
        if self.is_dev_env():
            return ["http://localhost:4000", "http://127.0.0.1:4000", "http://localhost:5173", "http://127.0.0.1:5173"]
        return []

    def get_allowed_sso_redirect_uris(self) -> list[str]:
        allowed: list[str] = []
        seen: set[str] = set()
        candidates: list[str] = []
        if self.sso_redirect_uri and self.sso_redirect_uri.strip():
            candidates.append(self.sso_redirect_uri.strip())
        if self.sso_allowed_redirect_uris and self.sso_allowed_redirect_uris.strip():
            candidates.extend(u.strip() for u in self.sso_allowed_redirect_uris.split(",") if u.strip())
        for uri in candidates:
            if uri not in seen:
                seen.add(uri)
                allowed.append(uri)
        return allowed

    def get_permit_keyring(self) -> Tuple[str, Dict[str, str]]:
        """
        Returns (active_kid, {kid: secret}) for MCP permit signing & verification.
        Outside explicit dev environments (development, local, test), refuses to start
        if no permit signing key is configured.
        """
        keyring: Dict[str, str] = {}
        raw_keys = (self.mcp_permit_keys or "").strip()
        if raw_keys:
            if raw_keys.startswith("{"):
                parsed = json.loads(raw_keys)
                if not isinstance(parsed, dict):
                    raise ValueError("MCP_PERMIT_KEYS JSON must be an object mapping kid -> secret")
                keyring = {str(k).strip(): str(v).strip() for k, v in parsed.items() if str(k).strip() and str(v).strip()}
            else:
                for pair in raw_keys.split(","):
                    if ":" in pair:
                        k, v = pair.split(":", 1)
                        if k.strip() and v.strip():
                            keyring[k.strip()] = v.strip()

        if not keyring and self.mcp_permit_secret and self.mcp_permit_secret.strip():
            active_kid = (self.mcp_permit_active_kid or "v1").strip()
            keyring[active_kid] = self.mcp_permit_secret.strip()

        if not keyring:
            if self.is_dev_env():
                return DEV_PERMIT_KEYRING_KID, {DEV_PERMIT_KEYRING_KID: DEV_PERMIT_KEYRING_SECRET}
            raise RuntimeError(
                "MCP permit signing key must be configured outside dev environments "
                "(set TRULIN_MCP_PERMIT_SECRET or MCP_PERMIT_KEYS)."
            )

        if not self.is_dev_env():
            for kid, secret in keyring.items():
                if secret == DEV_PERMIT_KEYRING_SECRET:
                    raise RuntimeError(
                        f"Permit signing key '{kid}' cannot use the dev fallback secret outside dev environments."
                    )
                if len(secret) < 32:
                    raise RuntimeError(
                        f"Permit signing key '{kid}' must be at least 32 characters outside dev environments."
                    )

        active_kid = (self.mcp_permit_active_kid or "").strip()
        if active_kid not in keyring:
            active_kid = next(iter(keyring.keys()))
        return active_kid, keyring

    model_config = SettingsConfigDict(
        env_file=(PROJECT_ROOT / ".env", Path(__file__).resolve().parents[2] / ".env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()