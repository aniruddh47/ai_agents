"""Reusable asynchronous BaseAgent contract."""

from abc import ABC, abstractmethod
from time import perf_counter
from typing import Any

from pydantic import ValidationError

from .schemas import AgentError, AgentResponse, TaskRequest


class BaseAgent(ABC):
    """All production agents implement this stable execution boundary."""

    agent_id: str

    def __init__(self, gateway: Any):
        self.gateway = gateway

    async def execute(self, request: TaskRequest | dict[str, Any]) -> AgentResponse:
        """Validate, execute, and normalize failures into AgentResponse."""

        started = perf_counter()
        try:
            validated = request if isinstance(request, TaskRequest) else TaskRequest.model_validate(request)
            if validated.agent_id != self.agent_id:
                raise ValueError(
                    f"Request agent_id '{validated.agent_id}' does not match '{self.agent_id}'"
                )
            result = await self.run(validated)
            if isinstance(result, AgentResponse):
                return result.model_copy(update={"execution_time": perf_counter() - started})
            return AgentResponse(
                task_id=validated.task_id,
                agent_id=self.agent_id,
                status="success",
                result=result,
                execution_time=perf_counter() - started,
            )
        except (ValidationError, ValueError) as exc:
            task_id = request.task_id if isinstance(request, TaskRequest) else str(request.get("task_id", "unknown")) if isinstance(request, dict) else "unknown"
            return AgentResponse(
                task_id=task_id,
                agent_id=self.agent_id,
                status="error",
                errors=[AgentError(code="invalid_request", message=str(exc))],
                execution_time=perf_counter() - started,
            )
        except Exception as exc:  # Boundary intentionally prevents provider leakage.
            task_id = request.task_id if isinstance(request, TaskRequest) else str(request.get("task_id", "unknown")) if isinstance(request, dict) else "unknown"
            return AgentResponse(
                task_id=task_id,
                agent_id=self.agent_id,
                status="error",
                errors=[AgentError(code=getattr(exc, "code", "agent_execution_error"), message=str(exc))],
                execution_time=perf_counter() - started,
            )

    @abstractmethod
    async def run(self, request: TaskRequest) -> Any:
        """Implement the agent-specific task behavior."""

