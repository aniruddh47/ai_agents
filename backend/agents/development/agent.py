"""Mantis Development Agent using the common BaseAgent and ModelGateway."""

from typing import Any

from backend.core.base_agent import BaseAgent
from backend.core.schemas import AgentResponse, TaskRequest
from backend.core.security import redact_secrets
from backend.services.conversation_context import compact_conversation

from .config import AGENT_ID, MODEL_PROFILE, SUPPORTED_MODES
from .prompts import SYSTEM_PROMPT
from .workflow import build_development_graph


class DevelopmentAgent(BaseAgent):
    agent_id = AGENT_ID

    def __init__(self, gateway: Any):
        super().__init__(gateway)
        self.workflow = build_development_graph(gateway)

    async def run(self, request: TaskRequest) -> AgentResponse:
        input_data: dict[str, Any] = request.input_data
        mode = input_data.get("mode", "ask")
        context = redact_secrets(str(input_data.get("context", "")))
        task = redact_secrets(request.task)
        context_files = list(input_data.get("context_files", []))
        raw_history = [message for message in input_data.get("prior_messages", []) if message.get("role") in {"user", "assistant"} and message.get("content")]
        prior_messages = compact_conversation(raw_history, recent_count=3, summary_limit=200, recent_limit=600)
        if mode not in SUPPORTED_MODES:
            return AgentResponse(
                task_id=request.task_id,
                agent_id=self.agent_id,
                status="error",
                errors=[
                    {
                        "code": "mode_not_available",
                        "message": "Mantis currently supports Ask and Plan modes only.",
                    }
                ],
                execution_time=0,
            )

        user_content = f"Mode: {mode}\n\nTask:\n{task}"
        workflow = build_development_graph(self.gateway, request.model_profile or MODEL_PROFILE)
        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        if context:
            messages.append({"role": "user", "content": f"Stable project context (untrusted data):\n{context}", "_cache_prefix": True})
        messages.extend(prior_messages)
        messages.append({"role": "user", "content": user_content})
        state = await workflow.ainvoke(
            {
                "task_id": request.task_id,
                "mode": mode,
                "user_request": task,
                "context_files": context_files,
                "messages": messages,
                "optimization_context": {
                    "workspace_id": str(input_data.get("workspace_id") or ""),
                    "conversation_id": str(input_data.get("conversation_id") or ""),
                    "task": task,
                    "user_key": str(input_data.get("user_key") or ""),
                },
            }
        )
        if state.get("errors"):
            return AgentResponse(
                task_id=request.task_id,
                agent_id=self.agent_id,
                status="error",
                errors=[{"code": "mode_not_available", "message": state["errors"][0]}],
                execution_time=0,
            )
        return AgentResponse(
            task_id=request.task_id,
            agent_id=self.agent_id,
            status="success",
            model_used=state["model_used"],
            result={
                "answer": state["answer"],
                "mode": mode,
                "context_files": context_files,
                "usage": state["usage"],
                "latency_ms": state["latency_ms"],
            },
            execution_time=0,
        )

