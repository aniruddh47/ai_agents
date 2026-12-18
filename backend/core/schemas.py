"""Shared Pydantic contracts for agents, providers, and the API."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class TaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(min_length=1, max_length=128)
    agent_id: str = Field(min_length=1, max_length=128)
    task: str = Field(min_length=1, max_length=20_000)
    input_data: dict[str, Any] = Field(default_factory=dict)
    context: dict[str, Any] = Field(default_factory=dict)
    priority: Literal["low", "normal", "high", "critical"] = "normal"
    model_profile: str | None = Field(default=None, min_length=1, max_length=64)


class Artifact(BaseModel):
    name: str
    type: str = "text"
    content: Any


class AgentError(BaseModel):
    code: str
    message: str


class AgentResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    agent_id: str
    status: Literal["success", "error"]
    model_used: str | None = None
    result: Any = None
    artifacts: list[Artifact] = Field(default_factory=list)
    errors: list[AgentError] = Field(default_factory=list)
    execution_time: float = Field(ge=0)


class ProviderRequest(BaseModel):
    model_id: str
    messages: list[dict[str, Any]] = Field(min_length=1)
    response_format: dict[str, Any] | None = None
    tools: list[dict[str, Any]] | None = None
    tool_choice: dict[str, Any] | str | None = None
    timeout: float = Field(default=60.0, gt=0)
    max_tokens: int = Field(default=2048, ge=1, le=16384)
    diagnostics_previous_message_id: str | None = None
    diagnostics_enabled: bool = False


class TokenUsage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cache_creation_tokens: int = 0
    cache_read_tokens: int = 0


class ProviderResponse(BaseModel):
    content: str = ""
    model: str
    usage: TokenUsage = Field(default_factory=TokenUsage)
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    raw: Any = None
    message_id: str | None = None
    diagnostics: dict[str, Any] | None = None


class ModelResponse(BaseModel):
    model_used: str
    content: str
    structured_data: Any = None
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    usage: TokenUsage = Field(default_factory=TokenUsage)
    latency_ms: float = Field(ge=0)


class ModelTestRequest(BaseModel):
    profile: str = Field(default="general", min_length=1, max_length=64)
    prompt: str = Field(default="Return the word READY.", min_length=1, max_length=4_000)


class HealthResponse(BaseModel):
    status: str
    environment: str
    provider: str

