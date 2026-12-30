"""Environment and YAML-backed configuration."""

import os
import re
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import AliasChoices, BaseModel, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .exceptions import ConfigurationError, UnauthorizedModelError


PROJECT_ROOT = Path(__file__).resolve().parents[2]


class ModelProfile(BaseModel):
    """A centrally configured, approved model profile."""

    name: str
    model_id: str
    provider: str = "anthropic"
    purpose: str
    approved: bool = True
    supports_json: bool = True
    supports_tools: bool = True
    alias: str | None = None
    display_name: str | None = None
    family: str | None = None
    context_capacity: int = 200_000
    max_output_tokens: int = 8_192
    input_price_per_mtok: Decimal = Decimal("0")
    output_price_per_mtok: Decimal = Decimal("0")
    cache_creation_price_per_mtok: Decimal = Decimal("0")
    cache_read_price_per_mtok: Decimal = Decimal("0")
    supports_streaming: bool = True
    supports_vision: bool = True
    supports_reasoning: bool = False
    enabled: bool = True


class ModelCatalog(BaseModel):
    approved_models: list[str]
    profiles: dict[str, ModelProfile]

    def profile(self, name: str) -> ModelProfile:
        try:
            selected = self.profiles[name]
        except KeyError as exc:
            raise ConfigurationError(f"Unknown model profile: {name}") from exc
        if (
            not selected.approved
            or selected.model_id not in self.approved_models
        ):
            raise UnauthorizedModelError(f"Model profile is not approved: {name}")
        return selected

    def alias(self, name: str) -> ModelProfile:
        normalized = name.strip().lower()
        if normalized == "auto":
            normalized = "sonnet" if "sonnet" in self.profiles else "reasoning" if "reasoning" in self.profiles else "general"
        # Persisted runs from pre-Claude releases used these generic profile
        # names. Resolve them to the default Claude tier when loading an old
        # checkpoint, while keeping the public catalog Claude-only.
        if normalized not in self.profiles and normalized in {"general", "coding", "reasoning", "planning", "haiku", "sonnet", "opus"}:
            if "sonnet" in self.profiles:
                normalized = "sonnet"
            elif "reasoning" in self.profiles:
                normalized = "reasoning"
            elif "general" in self.profiles:
                normalized = "general"
        if normalized in self.profiles:
            return self.profile(normalized)
        for profile in self.profiles.values():
            if (profile.alias or "").strip().lower() == normalized:
                if not profile.enabled:
                    raise UnauthorizedModelError(f"Model profile is disabled: {name}")
                return self.profile(profile.name)
        raise ConfigurationError(f"Unknown model alias: {name}")


class ProviderConfig(BaseModel):
    name: str
    base_url: str = ""
    api_key_env: str
    models: list[str] = Field(default_factory=list)
    supports_tools: bool = False
    approved_for_repo_code: bool = False
    priority: int = 100


class ProviderCatalog(BaseModel):
    providers: list[ProviderConfig] = Field(default_factory=list)

    def config_for(self, model_id: str) -> ProviderConfig | None:
        candidates = [provider for provider in self.providers if model_id in provider.models]
        return sorted(candidates, key=lambda item: item.priority)[0] if candidates else None

    def eligible(self, model_id: str, *, require_tools: bool = False) -> ProviderConfig | None:
        candidates = [
            provider for provider in self.providers
            if model_id in provider.models
            and provider.approved_for_repo_code
            and (not require_tools or provider.supports_tools)
        ]
        return sorted(candidates, key=lambda item: item.priority)[0] if candidates else None


class Settings(BaseSettings):
    """Runtime settings. Secrets are loaded from environment only."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    app_env: str = "development"
    port: int = Field(default=8001, ge=1, le=65535, validation_alias=AliasChoices("PORT", "port"))
    model_provider: str = "anthropic"
    groq_api_key: str | None = Field(default=None, repr=False)
    anthropic_api_key: str | None = Field(default=None, repr=False)
    default_model_profile: str = "auto"
    development_agent_provider: str = "anthropic"
    development_agent_model: str = "sonnet"
    anthropic_live_calls_enabled: bool = False
    anthropic_model_routing: str = "auto"
    anthropic_opus_require_approval: bool = True
    anthropic_cross_provider_fallback: bool = True
    anthropic_max_request_cost_usd: Decimal = Field(default=Decimal("0"), ge=0)
    anthropic_max_session_cost_usd: Decimal = Field(default=Decimal("0"), ge=0)
    anthropic_max_daily_cost_usd: Decimal = Field(default=Decimal("0"), ge=0)
    anthropic_max_total_cost_usd: Decimal = Field(default=Decimal("0"), ge=0)
    purchased_credit_reference_usd: Decimal | None = Field(
        default=None,
        ge=0,
        validation_alias=AliasChoices("MANTIS_PURCHASED_CREDIT_REFERENCE_USD", "purchased_credit_reference_usd"),
    )
    anthropic_prompt_caching_enabled: bool = False
    anthropic_prompt_cache_min_tokens: int = Field(default=1_000, ge=0)
    allow_paid_models: bool = False
    model_timeout: float = 60.0
    model_max_retries: int = Field(default=2, ge=0, le=5)
    agent_max_token_budget: int = Field(default=100_000, ge=1_000, le=200_000, validation_alias=AliasChoices("MANTIS_AGENT_MAX_TOKENS", "AGENT_MAX_TOKEN_BUDGET", "agent_max_token_budget"))
    agent_execution_engine: str = Field(
        default="legacy",
        validation_alias=AliasChoices("MANTIS_AGENT_EXECUTION_ENGINE", "agent_execution_engine"),
    )
    development_api_token: str | None = Field(default=None, repr=False)
    # Optional semicolon-separated roots that browser users may open. When unset,
    # development mode keeps the existing local workflow and accepts any local
    # directory; deployments should set this explicitly.
    mantis_workspace_roots: str | None = Field(default=None, repr=False)
    mantis_allowed_origins: str | None = Field(default=None, repr=False)
    mantis_require_postgres: bool = Field(
        default=False,
        validation_alias=AliasChoices("mantis_require_postgres", "MANTIS_REQUIRE_POSTGRES"),
    )
    database_backend: str = Field(default="sqlite", validation_alias=AliasChoices("database_backend", "DATABASE_BACKEND", "DB_TYPE"))
    database_synchronization: bool = Field(default=False, validation_alias=AliasChoices("DATABASE_SYNCHRONIZATION", "database_synchronization"))
    database_url: str | None = Field(default=None, repr=False, validation_alias=AliasChoices("DATABASE_URL", "database_url"))
    database_host: str = Field(default="127.0.0.1", validation_alias=AliasChoices("DATABASE_HOST", "database_host"))
    database_port: int = Field(default=5432, validation_alias=AliasChoices("DATABASE_PORT", "database_port"))
    database_name: str = Field(default="mantis", validation_alias=AliasChoices("DATABASE_NAME", "database_name"))
    database_user: str = Field(default="mantis", validation_alias=AliasChoices("DATABASE_USER", "database_user"))
    database_password: SecretStr | None = Field(default=None, repr=False, validation_alias=AliasChoices("database_password", "DATABASE_PASSWORD", "DB_PASS"))
    database_schema: str = Field(default="mantis", validation_alias=AliasChoices("DATABASE_SCHEMA", "database_schema"))

    @field_validator("database_backend")
    @classmethod
    def normalize_database_backend(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized in {"postgres", "postgresql"}:
            return "postgresql"
        if normalized != "sqlite":
            raise ValueError("DATABASE_BACKEND must be 'sqlite' or 'postgresql'")
        return normalized

    def validate_database_requirement(self) -> None:
        """Fail startup instead of silently falling back to SQLite."""
        if self.mantis_require_postgres and self.database_backend != "postgresql":
            raise ConfigurationError(
                "PostgreSQL is required (MANTIS_REQUIRE_POSTGRES=true), "
                "but DATABASE_BACKEND is not set to 'postgresql'."
            )

    @field_validator("agent_execution_engine")
    @classmethod
    def validate_agent_execution_engine(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"legacy", "agent_loop"}:
            raise ValueError("MANTIS_AGENT_EXECUTION_ENGINE must be 'legacy' or 'agent_loop'")
        return normalized

    @field_validator("database_schema")
    @classmethod
    def validate_database_schema(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", normalized):
            raise ValueError("DATABASE_SCHEMA must be a valid PostgreSQL identifier")
        return normalized

    @field_validator("database_password", mode="before")
    @classmethod
    def normalize_database_password(cls, value: object) -> object:
        return None if value is None or str(value).strip() == "" else value

    @property
    def is_live_provider_configured(self) -> bool:
        provider = self.development_agent_provider.strip().lower()
        if provider == "groq":
            return bool(self.groq_api_key)
        if provider == "anthropic":
            return bool(self.anthropic_api_key)
        return bool(os.environ.get(f"{provider.upper()}_API_KEY"))


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


class DatabaseSettings(BaseSettings):
    """Database-specific compatibility settings."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    backend: str = Field(default="sqlite", validation_alias=AliasChoices("DATABASE_BACKEND", "DB_TYPE", "backend"))
    synchronization: bool = Field(default=False, validation_alias=AliasChoices("DATABASE_SYNCHRONIZATION", "synchronization"))
    host: str = Field(default="127.0.0.1", validation_alias=AliasChoices("DATABASE_HOST", "DB_HOST", "host"))
    port: int = Field(default=5432, ge=1, le=65535, validation_alias=AliasChoices("DATABASE_PORT", "DB_PORT", "port"))
    database: str = Field(default="mantis", validation_alias=AliasChoices("DATABASE_NAME", "DB_NAME", "database"))
    user: str = Field(default="mantis", validation_alias=AliasChoices("DATABASE_USER", "DB_USER", "user"))
    password: SecretStr | None = Field(default=None, repr=False, validation_alias=AliasChoices("DATABASE_PASSWORD", "DB_PASS", "password"))
    database_schema: str = Field(default="mantis", validation_alias=AliasChoices("DATABASE_SCHEMA", "DB_SCHEMA", "database_schema"))
    url: str | None = Field(default=None, repr=False, validation_alias=AliasChoices("DATABASE_URL", "url"))
    sslmode: str = "prefer"

    @field_validator("backend")
    @classmethod
    def normalize_legacy_backend(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized in {"postgres", "postgresql"}:
            return "postgresql"
        if normalized != "sqlite":
            raise ValueError("Database backend must be 'sqlite' or 'postgresql'")
        return normalized

    @field_validator("password", mode="before")
    @classmethod
    def normalize_legacy_password(cls, value: object) -> object:
        return None if value is None or str(value).strip() == "" else value


@lru_cache(maxsize=1)
def get_database_settings() -> DatabaseSettings:
    return DatabaseSettings()


@lru_cache(maxsize=1)
def get_model_catalog() -> ModelCatalog:
    path = PROJECT_ROOT / "configs" / "models.yaml"
    try:
        with path.open("r", encoding="utf-8") as stream:
            raw: dict[str, Any] = yaml.safe_load(stream) or {}
        return ModelCatalog.model_validate(raw)
    except (OSError, yaml.YAMLError, ValueError) as exc:
        raise ConfigurationError(f"Unable to load model configuration: {path}") from exc


@lru_cache(maxsize=1)
def get_provider_catalog() -> ProviderCatalog:
    path = PROJECT_ROOT / "configs" / "providers.yaml"
    try:
        with path.open("r", encoding="utf-8") as stream:
            raw: dict[str, Any] = yaml.safe_load(stream) or {}
        return ProviderCatalog.model_validate(raw)
    except (OSError, yaml.YAMLError, ValueError) as exc:
        raise ConfigurationError(f"Unable to load provider configuration: {path}") from exc

