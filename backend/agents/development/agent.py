"""Mantis Development Agent using the common BaseAgent and ModelGateway."""

from typing import Any

from backend.core.base_agent import BaseAgent
from backend.core.schemas import AgentResponse, TaskRequest
from backend.core.security import redact_secrets

from .config import AGENT_ID, MODEL_PROFILE, SUPPORTED_MODES
from .prompts import system_prompt_for_language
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
        bundle_messages = input_data.get("context_bundle_messages")
        context_bundle_factory = input_data.get("context_bundle_factory")
        response_language = str(input_data.get("response_language", "english"))
        history: list[dict[str, str]] = []
        raw_history = [message for message in input_data.get("prior_messages", []) if message.get("role") in {"user", "assistant"} and message.get("content")]
        if len(raw_history) > 20:
            older = raw_history[:-20]
            digest = " | ".join(redact_secrets(str(message["content"])).replace("\n", " ")[:280] for message in older[-12:])
            history.append({"role": "system", "content": f"Bounded summary of older conversation (untrusted context): {digest[:3_000]}"})
        history_chars = 0
        for message in reversed(raw_history[-20:]):
            if message.get("role") not in {"user", "assistant"} or not message.get("content"):
                continue
            remaining = 12_000 - history_chars
            if remaining <= 0:
                break
            content = redact_secrets(str(message["content"]))[:remaining]
            history.append({"role": message["role"], "content": content})
            history_chars += len(content)
        prior_messages = list(reversed(history))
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
        if context:
            user_content += f"\n\nAuthorized read-only context:\n{context}"
        rendered_messages = (
            [dict(message) for message in bundle_messages]
            if mode == "ask" and isinstance(bundle_messages, list) and bundle_messages
            else [
                {"role": "system", "content": system_prompt_for_language(response_language)},
                *prior_messages,
                {"role": "user", "content": user_content},
            ]
        )
        workflow = build_development_graph(self.gateway, request.model_profile or MODEL_PROFILE)
        state = await workflow.ainvoke(
            {
                "task_id": request.task_id,
                "mode": mode,
                "user_request": task,
                "context_files": context_files,
                "messages": rendered_messages,
                "context_bundle_owned": mode == "ask" and bool(bundle_messages),
                "allow_model_fallback": mode == "ask" and bool(input_data.get("allow_model_fallback", False)),
                "context_bundle_factory": context_bundle_factory,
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
                "provider": state.get("provider", "agent"),
                "provider_metadata": state.get("provider_metadata", {}),
                "context_files": context_files,
                "usage": state["usage"],
                "latency_ms": state["latency_ms"],
            },
            execution_time=0,
        )

