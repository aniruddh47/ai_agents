"""Environment and YAML-backed configuration."""

import os
import re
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
    provider: str = "groq"
    purpose: str
    approved: bool = True
    supports_json: bool = True
    supports_tools: bool = True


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
    )

    app_env: str = "development"
    model_provider: str = "groq"
    groq_api_key: str | None = Field(default=None, repr=False)
    default_model_profile: str = "general"
    allow_paid_models: bool = False
    model_timeout: float = 60.0
    model_max_retries: int = Field(default=2, ge=0, le=5)
    development_api_token: str | None = Field(default=None, repr=False)
    # Optional semicolon-separated roots that browser users may open. When unset,
    # development mode keeps the existing local workflow and accepts any local
    # directory; deployments should set this explicitly.
    mantis_workspace_roots: str | None = Field(default=None, repr=False)
    mantis_allowed_origins: str | None = Field(default=None, repr=False)
    database_backend: str = Field(default="sqlite", validation_alias=AliasChoices("DATABASE_BACKEND", "database_backend"))
    database_url: str | None = Field(default=None, repr=False, validation_alias=AliasChoices("DATABASE_URL", "database_url"))
    database_host: str = Field(default="127.0.0.1", validation_alias=AliasChoices("DATABASE_HOST", "database_host"))
    database_port: int = Field(default=5432, validation_alias=AliasChoices("DATABASE_PORT", "database_port"))
    database_name: str = Field(default="mantis", validation_alias=AliasChoices("DATABASE_NAME", "database_name"))
    database_user: str = Field(default="mantis", validation_alias=AliasChoices("DATABASE_USER", "database_user"))
    database_password: SecretStr | None = Field(default=None, repr=False, validation_alias=AliasChoices("DATABASE_PASSWORD", "DB_PASS", "database_password"))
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
        provider = self.model_provider.strip().lower()
        if provider == "groq":
            return bool(self.groq_api_key)
        return bool(os.environ.get(f"{provider.upper()}_API_KEY"))


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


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

