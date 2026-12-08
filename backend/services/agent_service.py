"""Bounded LangGraph Agent Mode workflow with an approval boundary."""

from __future__ import annotations

from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from backend.agents.development.schemas import AgentTaskResponse, ChangeSet
from backend.core.exceptions import FrameworkError
from backend.providers.model_gateway import ModelGateway
from backend.services.edit_service import EditService
from backend.services.workspace_service import WorkspaceService
from backend.tools.repository import RepositoryTools


class AgentState(TypedDict, total=False):
    task_id: str
    workspace_id: str
    task: str
    context: str
    progress: list[str]
    status: str
    plan: str
    inspection: dict[str, Any]
    change_set: ChangeSet
    error: str


class AgentService:
    def __init__(self, gateway: ModelGateway, workspace_service: WorkspaceService, edit_service: EditService):
        self.gateway = gateway
        self.workspace_service = workspace_service
        self.edit_service = edit_service
        self.tools = RepositoryTools(workspace_service)
        self.tasks: dict[str, AgentState] = {}
        self.cancelled: set[str] = set()
        self.graph = self._build_graph()

    def _build_graph(self):
        graph = StateGraph(AgentState)

        def validate(state: AgentState) -> AgentState:
            progress = [*state.get("progress", []), "Understanding request", "Validating workspace"]
            try:
                self.workspace_service.root_for(state["workspace_id"])
            except FrameworkError as exc:
                return {"progress": progress, "status": "failed", "error": str(exc)}
            return {"progress": progress}

        def inspect(state: AgentState) -> AgentState:
            if state["task_id"] in self.cancelled:
                return {"status": "cancelled", "progress": [*state.get("progress", []), "Cancelled"]}
            inspection = self.tools.inspect_repository(state["workspace_id"])
            files = self.tools.list_files(state["workspace_id"])
            return {"inspection": {"summary": inspection, "files": files}, "progress": [*state.get("progress", []), "Inspecting repository", "Reading relevant files"]}

        async def plan(state: AgentState) -> AgentState:
            if state["task_id"] in self.cancelled:
                return {"status": "cancelled", "progress": [*state.get("progress", []), "Cancelled"]}
            response = await self.gateway.complete(
                [
                    {"role": "system", "content": "You are Mantis Agent Mode. Produce a concise implementation plan from the authorized repository inspection. Do not claim edits or test execution."},
                    {"role": "user", "content": f"Task: {state['task']}\nInspection: {state['inspection']}\nContext: {state.get('context', '')}"},
                ],
                profile="reasoning",
                allow_fallback=False,
            )
            return {"plan": response.content, "progress": [*state.get("progress", []), "Creating implementation plan", "Analyzing requirements"]}

        async def propose(state: AgentState) -> AgentState:
            if state["task_id"] in self.cancelled:
                return {"status": "cancelled", "progress": [*state.get("progress", []), "Cancelled"]}
            context = f"AGENT PLAN:\n{state.get('plan', '')}\n\nREPOSITORY INSPECTION:\n{state.get('inspection', {})}\n\nUSER CONTEXT:\n{state.get('context', '')}"
            change_set = await self.edit_service.propose(state["task_id"], state["workspace_id"], state["task"], context)
            return {"change_set": change_set, "status": "pending_approval", "progress": [*state.get("progress", []), "Generating proposed changes", "Waiting for approval"]}

        def route_after_validate(state: AgentState) -> str:
            return "error" if state.get("status") == "failed" else "inspect"

        def route_after_inspect(state: AgentState) -> str:
            return "cancelled" if state.get("status") == "cancelled" else "plan"

        def route_after_plan(state: AgentState) -> str:
            return "cancelled" if state.get("status") == "cancelled" else "propose"

        graph.add_node("validate", validate)
        graph.add_node("inspect", inspect)
        graph.add_node("create_plan", plan)
        graph.add_node("propose_changes", propose)
        graph.add_node("agent_error", lambda state: {})
        graph.add_node("agent_cancelled", lambda state: {})
        graph.add_edge(START, "validate")
        graph.add_conditional_edges("validate", route_after_validate, {"inspect": "inspect", "error": "agent_error"})
        graph.add_conditional_edges("inspect", route_after_inspect, {"plan": "create_plan", "cancelled": "agent_cancelled"})
        graph.add_conditional_edges("create_plan", route_after_plan, {"propose": "propose_changes", "cancelled": "agent_cancelled"})
        graph.add_edge("propose_changes", END)
        graph.add_edge("agent_error", END)
        graph.add_edge("agent_cancelled", END)
        return graph.compile()

    async def start(self, task_id: str, workspace_id: str, task: str, context: str) -> AgentTaskResponse:
        state = await self.graph.ainvoke({"task_id": task_id, "workspace_id": workspace_id, "task": task, "context": context, "progress": []})
        self.tasks[task_id] = state
        return AgentTaskResponse(task_id=task_id, status=state.get("status", "failed"), progress=state.get("progress", []), plan=state.get("plan", ""), changes=state.get("change_set"), error=state.get("error"))

    def cancel(self, task_id: str) -> AgentTaskResponse:
        self.cancelled.add(task_id)
        state = self.tasks.get(task_id, {"task_id": task_id})
        state["status"] = "cancelled"
        state["progress"] = [*state.get("progress", []), "Cancelled"]
        self.tasks[task_id] = state
        return AgentTaskResponse(task_id=task_id, status="cancelled", progress=state["progress"], plan=state.get("plan", ""), changes=state.get("change_set"))
