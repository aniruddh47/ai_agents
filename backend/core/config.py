"""Environment and YAML-backed configuration."""

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field
from pydantic import SecretStr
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
    github_client_id: str = Field(default="", repr=False)
    github_client_secret: str = Field(default="", repr=False)
    github_callback_url: str = ""
    github_oauth_redirect_uri: str = ""
    github_token_encryption_key: str = Field(default="", repr=False)
    github_token_db_path: str = Field(default="instance/github.sqlite3", repr=False)
    database_backend: str = "sqlite"
    database_url: str | None = Field(default=None, repr=False)
    database_host: str = "localhost"
    database_port: int = Field(default=5432, ge=1, le=65535)
    database_name: str = "mantis"
    database_user: str = "mantis"
    database_password: SecretStr | None = Field(default=None, repr=False)
    database_schema: str = "public"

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

