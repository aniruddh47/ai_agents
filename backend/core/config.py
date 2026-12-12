"""Environment and YAML-backed configuration."""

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
            or selected.provider.lower() != "groq"
        ):
            raise UnauthorizedModelError(f"Model profile is not approved: {name}")
        return selected


class Settings(BaseSettings):
    """Runtime settings. Secrets are loaded from environment only."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: str = "development"
    port: int = Field(default=8001, gt=0, le=65535)
    access_token_secret: SecretStr | None = Field(default=None, repr=False)
    email_port: int = Field(default=465, gt=0, le=65535)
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
    database_synchronization: bool | None = None
    database_url: str | None = Field(default=None, repr=False)

    @property
    def is_live_provider_configured(self) -> bool:
        return self.model_provider.lower() == "groq" and bool(self.groq_api_key)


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


class DatabaseSettings(BaseSettings):
    """Database defaults from YAML with local environment overrides."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    synchronization: bool = Field(
        default=False,
        validation_alias=AliasChoices("DATABASE_SYNCHRONIZATION", "synchronization"),
    )
    backend: str = Field(default="sqlite", validation_alias=AliasChoices("DB_TYPE", "backend"))
    host: str = Field(default="127.0.0.1", validation_alias=AliasChoices("DB_HOST", "host"))
    port: int = Field(default=5432, validation_alias=AliasChoices("DB_PORT", "port"))
    database: str = Field(default="mantis", validation_alias=AliasChoices("DB_NAME", "database"))
    user: str = Field(default="mantis", validation_alias=AliasChoices("DB_USER", "user"))
    database_schema: str = Field(
        default="mantis",
        validation_alias=AliasChoices("DB_SCHEMA", "database_schema"),
    )
    password: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("DB_PASS", "MANTIS_DB_PASSWORD"),
        repr=False,
    )
    sslmode: str = "prefer"

    @field_validator("backend")
    @classmethod
    def normalize_backend(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized == "postgres":
            return "postgresql"
        if normalized not in {"postgresql", "sqlite"}:
            raise ValueError("DB_TYPE must be 'postgres', 'postgresql', or 'sqlite'")
        return normalized

    @field_validator("database_schema")
    @classmethod
    def validate_database_schema(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized or not normalized.replace("_", "a").isalnum() or normalized[0].isdigit():
            raise ValueError("DB_SCHEMA must be a valid PostgreSQL identifier")
        return normalized

    @field_validator("password")
    @classmethod
    def empty_password_is_unset(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not value.get_secret_value():
            return None
        return value


@lru_cache(maxsize=1)
def get_database_settings() -> DatabaseSettings:
    path = PROJECT_ROOT / "configs" / "database.yaml"
    try:
        with path.open("r", encoding="utf-8") as stream:
            raw: dict[str, Any] = yaml.safe_load(stream) or {}
        configured = DatabaseSettings.model_validate(raw)
        environment = DatabaseSettings()
        overrides = {
            field_name: getattr(environment, field_name)
            for field_name in environment.model_fields_set
        }
        return configured.model_copy(update=overrides)
    except (OSError, yaml.YAMLError, ValueError) as exc:
        raise ConfigurationError(f"Unable to load database configuration: {path}") from exc

