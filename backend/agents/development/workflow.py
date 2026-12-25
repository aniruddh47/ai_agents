"""Bounded LangGraph workflow for the implemented A06 modes."""

from typing import Any

from langgraph.graph import END, START, StateGraph

from .config import MODEL_PROFILE, SUPPORTED_MODES
from .prompts import SYSTEM_PROMPT
from .state import DevelopmentState


def build_development_graph(gateway: Any, model_profile: str = MODEL_PROFILE) -> Any:
    graph = StateGraph(DevelopmentState)

    def validate(state: DevelopmentState) -> DevelopmentState:
        if state.get("mode", "ask") not in SUPPORTED_MODES:
            return {"errors": ["Mantis currently supports Ask and Plan modes only."]}
        return {}

    async def invoke_model(state: DevelopmentState) -> DevelopmentState:
        response = await gateway.complete(
            state["messages"],
            profile=model_profile,
            allow_fallback=bool(state.get("allow_model_fallback", False)),
            context_bundle_factory=state.get("context_bundle_factory"),
            limits={"context_bundle_owned": bool(state.get("context_bundle_owned"))},
        )
        return {
            "answer": response.content,
            "model_used": response.model_used,
            "provider": str(response.provider_metadata.get("provider") or getattr(gateway, "provider_name", "agent")),
            "provider_metadata": response.provider_metadata,
            "usage": response.usage.model_dump(),
            "latency_ms": response.latency_ms,
        }

    def route(state: DevelopmentState) -> str:
        return "error" if state.get("errors") else "invoke"

    graph.add_node("validate", validate)
    graph.add_node("invoke_model", invoke_model)
    graph.add_node("error", lambda state: {})
    graph.add_edge(START, "validate")
    graph.add_conditional_edges("validate", route, {"invoke": "invoke_model", "error": "error"})
    graph.add_edge("invoke_model", END)
    graph.add_edge("error", END)
    return graph.compile()
