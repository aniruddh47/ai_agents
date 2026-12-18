"""Environment and YAML-backed configuration."""

from functools import lru_cache
from pathlib import Path
from typing import Any
import json

import yaml
from pydantic import BaseModel, Field, SecretStr, field_validator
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
    input_price_per_mtok: float = 0
    output_price_per_mtok: float = 0
    cache_creation_price_per_mtok: float = 0
    cache_read_price_per_mtok: float = 0
    max_output_tokens: int = 8192
    context_capacity: int = 128000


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
    anthropic_api_key: str | None = Field(default=None, repr=False)
    anthropic_simple_model: str = "claude-haiku-5-5"
    anthropic_complex_model: str = "claude-sonnet-5-5"
    anthropic_max_tokens: int = Field(default=8192, ge=256, le=16384)
    anthropic_daily_limit_usd: float = Field(default=0, ge=0)
    anthropic_monthly_limit_usd: float = Field(default=0, ge=0)
    anthropic_warning_percent: int = Field(default=80, ge=1, le=100)
    anthropic_model_pricing_json: str = Field(default="", repr=False)
    anthropic_live_calls_enabled: bool = False
    anthropic_prompt_caching_enabled: bool = True
    token_optimization_enabled: bool = True
    token_optimization_max_input_tokens: int = Field(default=96_000, ge=4_000, le=1_000_000)
    anthropic_max_request_cost_usd: float = Field(default=0, ge=0)
    anthropic_max_session_cost_usd: float = Field(default=0, ge=0)
    anthropic_max_daily_cost_usd: float = Field(default=0, ge=0)
    anthropic_max_total_cost_usd: float = Field(default=0, ge=0)
    development_agent_model: str = "sonnet"
    brave_search_api_key: str | None = Field(default=None, repr=False)
    default_model_profile: str = "general"
    allow_paid_models: bool = False
    model_timeout: float = 60.0
    model_max_retries: int = Field(default=2, ge=0, le=5)
    agent_validation_retries: int = Field(default=3, ge=0, le=5)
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

    @field_validator("database_password", mode="before")
    @classmethod
    def empty_database_password_is_unset(cls, value: object) -> object:
        return None if value == "" else value

    @property
    def is_live_provider_configured(self) -> bool:
        return (self.model_provider.lower() == "groq" and bool(self.groq_api_key)) or (self.model_provider.lower() == "anthropic" and bool(self.anthropic_api_key))

    def model_pricing(self) -> dict[str, dict[str, float]]:
        defaults: dict[str, dict[str, float]] = {}
        try:
            catalog = get_model_catalog()
            for profile in catalog.profiles.values():
                if profile.provider.lower() != "anthropic":
                    continue
                rates = {
                    "input": profile.input_price_per_mtok,
                    "output": profile.output_price_per_mtok,
                    "cache_write": profile.cache_creation_price_per_mtok,
                    "cache_read": profile.cache_read_price_per_mtok,
                }
                if any(rates.values()):
                    defaults[profile.model_id] = rates
        except (ConfigurationError, AttributeError):
            pass
        if not defaults:
            defaults = {
                "claude-haiku-5-5": {"input": 0.1, "output": 0.5, "cache_write": 0.125, "cache_read": 0.01},
                "claude-sonnet-5-5": {"input": 2.0, "output": 10.0, "cache_write": 2.5, "cache_read": 0.1},
            }
        if self.anthropic_model_pricing_json:
            try:
                overrides = json.loads(self.anthropic_model_pricing_json)
                if isinstance(overrides, dict):
                    defaults.update({str(k): {str(kk): float(vv) for kk, vv in val.items()} for k, val in overrides.items() if isinstance(val, dict)})
            except (ValueError, TypeError):
                pass
        return defaults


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

