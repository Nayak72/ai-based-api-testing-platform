from functools import lru_cache
from pathlib import Path

from cryptography.fernet import Fernet
from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# The API is run from ``backend/`` during local development, and its
# deployment-specific settings live beside that service. Environment variables
# still take precedence, so containers and hosted deployments can override it.
_env_file = Path(__file__).resolve().parents[1] / ".env"

# ``legacy_category`` reproduces the pre-V2.2 one-call-per-category behaviour for
# benchmarks only; ``gap_based`` is the default endpoint-centric strategy.
GENERATION_STRATEGIES = ("deterministic_only", "gap_based", "comprehensive", "legacy_category")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_env_file,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    @field_validator(
        "rate_limit_rps",
        "openrouter_api_key",
        "nim_api_key",
        mode="before",
    )
    @classmethod
    def empty_str_to_none(cls, v: object) -> object:
        if isinstance(v, str) and v.strip() == "":
            return None
        return v

    # App
    app_name: str = "API Testing Platform"
    app_version: str = "0.1.0"
    debug: bool = False
    environment: str = "development"

    # Server
    host: str = "0.0.0.0"
    port: int = 8000

    # MongoDB
    mongodb_uri: str = "mongodb://localhost:27017"
    mongodb_db: str = "api_testing"

    # JWT Auth
    secret_key: str = Field(default="your-super-secret-key-at-least-32-characters-long", min_length=32)
    algorithm: str = "HS256"
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 7
    max_refresh_tokens: int = 5

    # OpenRouter
    openrouter_api_key: str | None = None
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_default_model: str = ""
    openrouter_site_url: str = ""
    openrouter_site_name: str = ""

    # NVIDIA NIM
    nim_api_key: str | None = None
    nim_base_url: str = "https://integrate.api.nvidia.com/v1"
    nim_default_model: str = ""

    # AI Orchestrator
    ai_enabled: bool = True
    ai_provider: str = ""
    ai_primary_provider: str = ""  # legacy migration alias
    ai_enable_fallback: bool = False
    ai_fallback_provider: str = ""
    ai_failure_policy: str = "deterministic"
    ai_max_retries_per_provider: int = 1
    ai_request_timeout: float = 60.0
    ai_max_output_tokens: int = 4096
    ai_max_calls_per_session: int = 60
    ai_max_tokens_per_session: int = 50000
    compatible_api_key: str | None = None
    compatible_base_url: str = ""
    compatible_model: str = ""
    provider_circuit_failures: int = 3
    provider_circuit_cooldown_seconds: float = 30.0
    max_tests_per_call: int = 20
    generation_concurrency: int = 3
    unit_deadline_seconds: float = 120.0
    resume_sessions_on_startup: bool = True
    max_active_sessions: int = Field(default=1, ge=1, le=32)
    triage_max_tokens_per_session: int = 12000
    min_generation_coverage: float = 0.8

    # Test Execution
    default_concurrency: int = 10
    default_request_timeout: float = 30.0
    default_max_retries: int = 1
    max_response_body_bytes: int = 51200

    # Rate Limiting (self-protection)
    rate_limit_rps: float | None = None

    # Reports
    reports_dir: str = "./data/reports"
    report_disclaimer: str = "AI-assisted API assessment. Findings are limited to the tested scope, available evidence and configured checks. This report is not a certified security audit."

    # Secrets Encryption
    secrets_encryption_key: str | None = None

    # CORS
    cors_origins: list[str] = ["http://localhost:5173", "http://localhost:3000"]

    # Logging
    log_level: str = "INFO"
    log_json: bool = False

    # RAG / Vector Store
    vector_dir: str = "./data/chroma"
    rag_enabled: bool = True
    rag_top_k: int = Field(default=4, ge=1, le=10)
    # Estimated tokens (whitespace words / 0.75) per knowledge chunk and overlap.
    rag_chunk_size: int = Field(default=450, ge=100, le=1000)
    rag_chunk_overlap: int = Field(default=60, ge=0, le=200)
    rag_spec_context_enabled: bool = False
    rag_lexical_fallback_enabled: bool = True
    rag_cache_enabled: bool = True
    rag_cache_max_entries: int = Field(default=256, ge=1, le=10000)
    rag_cache_ttl_seconds: float = Field(default=1800, ge=1, le=86400)
    embedding_provider: str = "sentence_transformers"
    embedding_model: str = "all-MiniLM-L6-v2"

    # Generation strategy and cache
    ai_generation_strategy: str = "gap_based"
    ai_max_calls_per_endpoint: int = Field(default=2, ge=0, le=5)
    ai_max_additional_cases_per_endpoint: int = Field(default=6, ge=0, le=20)
    generation_cache_enabled: bool = True
    generation_cache_ttl_seconds: int = Field(default=604800, ge=60, le=7776000)

    # Post-run analysis & isolated AI budget pools
    ai_generation_max_calls: int = Field(default=35, ge=1)
    ai_generation_max_tokens: int = Field(default=30000, ge=1)
    ai_analysis_max_calls: int = Field(default=8, ge=1)
    ai_analysis_max_tokens: int = Field(default=12000, ge=1)
    ai_repair_max_calls: int = Field(default=8, ge=0)
    ai_repair_max_tokens: int = Field(default=4000, ge=0)
    ai_triage_enabled: bool = True
    ai_max_triage_calls_per_session: int = Field(default=5, ge=0, le=20)
    ai_triage_batch_size: int = Field(default=4, ge=1, le=10)

    # VulnShop controlled demonstration configuration (synthetic identities only)
    vulnshop_base_url: str = "http://127.0.0.1:8001"
    vulnshop_alice_token: str = "vulnshop-alice-token-secret"
    vulnshop_bob_token: str = "vulnshop-bob-token-secret"
    vulnshop_admin_token: str = "vulnshop-admin-token-secret"

    # Instrumentation
    pipeline_timing_enabled: bool = True

    # Agentic Mode
    agentic_mode: bool = False
    local_llm_base_url: str = "http://localhost:11434/v1"
    local_llm_model: str = ""
    local_llm_timeout: float = 120.0

    # Target Safety
    online_max_rps: float = 2.0
    online_max_concurrency: int = 3

    @model_validator(mode="after")
    def validate_production_security(self) -> "Settings":
        """Production must never start with sample signing/encryption material."""
        if self.environment.casefold() != "production":
            return self

        placeholder_keys = {
            "your-super-secret-key-at-least-32-characters-long",
            "change-me",
            "secret",
            "example",
        }
        if self.debug or self.secret_key.casefold() in placeholder_keys or len(self.secret_key) < 32:
            raise ValueError("Production requires a non-placeholder SECRET_KEY of at least 32 characters")
        if not self.secrets_encryption_key:
            raise ValueError("Production requires SECRETS_ENCRYPTION_KEY")
        try:
            Fernet(self.secrets_encryption_key.encode())
        except Exception as exc:
            raise ValueError("SECRETS_ENCRYPTION_KEY must be a valid Fernet key") from exc
        if self.algorithm != "HS256":
            raise ValueError("Only JWT_ALGORITHM=HS256 is supported")
        return self

    @model_validator(mode="after")
    def validate_provider_configuration(self) -> "Settings":
        """Provider credentials, URLs, and models must come from the environment."""
        supported = {"nim", "openrouter", "ollama", "compatible"}
        if self.ai_provider and self.ai_primary_provider and self.ai_provider != self.ai_primary_provider:
            raise ValueError("AI_PROVIDER conflicts with legacy AI_PRIMARY_PROVIDER; remove the old setting")
        self.ai_provider = self.ai_provider or self.ai_primary_provider or "nim"
        self.ai_primary_provider = self.ai_provider
        if self.ai_failure_policy not in {"deterministic", "fail"}:
            raise ValueError("AI_FAILURE_POLICY must be deterministic or fail")
        if self.ai_max_retries_per_provider < 0 or self.ai_max_calls_per_session < 1 or self.ai_max_tokens_per_session < 1 or self.ai_max_output_tokens < 1:
            raise ValueError("AI budgets and retry limits must be positive")
        if self.ai_generation_strategy not in GENERATION_STRATEGIES:
            raise ValueError("AI_GENERATION_STRATEGY must be one of: " + ", ".join(GENERATION_STRATEGIES))
        if self.embedding_provider not in {"sentence_transformers", "none"}:
            raise ValueError("EMBEDDING_PROVIDER must be sentence_transformers or none (lexical retrieval only)")
        if self.rag_chunk_overlap * 2 > self.rag_chunk_size:
            raise ValueError("RAG_CHUNK_OVERLAP must be at most half of RAG_CHUNK_SIZE")
        if not self.ai_enabled:
            return self
        if self.ai_provider not in supported:
            raise ValueError("AI_PROVIDER must be one of: nim, openrouter, ollama, compatible")
        if self.ai_enable_fallback and self.ai_fallback_provider not in supported:
            raise ValueError("AI_ENABLE_FALLBACK requires a supported AI_FALLBACK_PROVIDER")
        if self.ai_enable_fallback and self.ai_provider == self.ai_fallback_provider:
            raise ValueError("AI_PROVIDER and AI_FALLBACK_PROVIDER must be different")
        configured = {
            "nim": (self.nim_api_key, self.nim_base_url, self.nim_default_model),
            "openrouter": (self.openrouter_api_key, self.openrouter_base_url, self.openrouter_default_model),
            "ollama": (self.local_llm_base_url, self.local_llm_model),
            "compatible": (self.compatible_base_url, self.compatible_model),
        }
        selected = {self.ai_provider}
        if self.ai_enable_fallback:
            selected.add(self.ai_fallback_provider)
        for provider in selected:
            if not all(configured[provider]):
                if provider == "ollama":
                    raise ValueError("ollama requires LOCAL_LLM_BASE_URL and LOCAL_LLM_MODEL in .env")
                raise ValueError(f"{provider} requires its configured URL, model, and required credentials in backend/.env")
            from urllib.parse import urlsplit
            url = {"nim": self.nim_base_url, "openrouter": self.openrouter_base_url,
                   "ollama": self.local_llm_base_url, "compatible": self.compatible_base_url}[provider]
            parsed = urlsplit(url)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
                raise ValueError(f"{provider} base URL must be an HTTP(S) URL without credentials, query, or fragment")
        return self

    def default_model_for(self, provider: str) -> str:
        return {
            "nim": self.nim_default_model,
            "openrouter": self.openrouter_default_model,
            "ollama": self.local_llm_model,
            "compatible": self.compatible_model,
        }.get(provider, "")

    def ai_snapshot(self) -> dict:
        """Non-secret settings relevant to the behavior of a session."""
        urls = {"nim": self.nim_base_url, "openrouter": self.openrouter_base_url,
                "ollama": self.local_llm_base_url, "compatible": self.compatible_base_url}
        fallback = self.ai_fallback_provider if self.ai_enabled and self.ai_enable_fallback else None
        return {"enabled": self.ai_enabled, "provider": self.ai_provider if self.ai_enabled else None,
                "model": self.default_model_for(self.ai_provider) if self.ai_enabled else None,
                "base_url": urls.get(self.ai_provider) if self.ai_enabled else None,
                "fallback_provider": fallback, "fallback_model": self.default_model_for(fallback) if fallback else None,
                "fallback_base_url": urls.get(fallback) if fallback else None,
                "failure_policy": self.ai_failure_policy, "timeout": self.ai_request_timeout,
                "max_calls": self.ai_max_calls_per_session, "max_tokens": self.ai_max_tokens_per_session,
                "max_output_tokens": self.ai_max_output_tokens, "max_retries": self.ai_max_retries_per_provider,
                "rag_enabled": self.rag_enabled, "rag_top_k": self.rag_top_k, "embedding_model": self.embedding_model,
                "embedding_provider": self.embedding_provider, "generation_strategy": self.ai_generation_strategy,
                "max_calls_per_endpoint": self.ai_max_calls_per_endpoint,
                "max_additional_cases_per_endpoint": self.ai_max_additional_cases_per_endpoint,
                "generation_max_calls": self.ai_generation_max_calls,
                "generation_max_tokens": self.ai_generation_max_tokens,
                "analysis_max_calls": self.ai_analysis_max_calls,
                "analysis_max_tokens": self.ai_analysis_max_tokens,
                "repair_max_calls": self.ai_repair_max_calls,
                "repair_max_tokens": self.ai_repair_max_tokens}

    def effective_configuration(self) -> dict:
        """Read-only, secret-free view of the environment configuration for the UI."""
        return {**self.ai_snapshot(), "rag_lexical_fallback_enabled": self.rag_lexical_fallback_enabled,
                "rag_spec_context_enabled": self.rag_spec_context_enabled, "rag_chunk_size": self.rag_chunk_size,
                "rag_chunk_overlap": self.rag_chunk_overlap, "rag_cache_enabled": self.rag_cache_enabled,
                "rag_cache_max_entries": self.rag_cache_max_entries, "rag_cache_ttl_seconds": self.rag_cache_ttl_seconds,
                "generation_cache_enabled": self.generation_cache_enabled,
                "generation_cache_ttl_seconds": self.generation_cache_ttl_seconds,
                "generation_concurrency": self.generation_concurrency, "ai_triage_enabled": self.ai_triage_enabled,
                "ai_max_triage_calls_per_session": self.ai_max_triage_calls_per_session,
                "ai_triage_batch_size": self.ai_triage_batch_size, "pipeline_timing_enabled": self.pipeline_timing_enabled,
                "vulnshop_base_url": self.vulnshop_base_url,
                "vulnshop_identities_configured": bool(self.vulnshop_alice_token and self.vulnshop_bob_token and self.vulnshop_admin_token)}


@lru_cache
def get_settings() -> Settings:
    return Settings()
