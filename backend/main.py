"""Minimal FastAPI application for the common agent framework."""

from fastapi import Depends, FastAPI, Header, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pathlib import Path
import secrets
import hmac

from backend.agents.development import DevelopmentAgent
from backend.api.development import router as development_router
from backend.agents.sample_agent import SampleAgent
from backend.core.agent_registry import AgentMetadata, AgentRegistry
from backend.core.config import PROJECT_ROOT, Settings, get_database_settings, get_settings
from backend.core.exceptions import FrameworkError
from backend.core.schemas import HealthResponse, ModelTestRequest
from backend.providers.model_gateway import ModelGateway
from backend.services.context_service import ContextService
from backend.agents.development.router import IntentRouter
from backend.services.conversation_service import ConversationService
from backend.services.code_runner import CodeRunner
from backend.services.execution_service import ExecutionService
from backend.services.task_service import TaskService
from backend.services.checkpoint_service import CheckpointService
from backend.services.edit_service import EditService
from backend.services.agent_service import AgentService
from backend.services.git_service import GitService
from backend.services.terminal_service import TerminalService
from backend.services.workspace_service import WorkspaceService
from backend.services.lsp_service import LspService
from backend.services.productivity_service import ProductivityService
from backend.services.history_service import HistoryService
from backend.services.memory_service import MemoryService
from backend.services.agent_task_store import AgentTaskStore
from backend.services.code_index_service import CodeIndexService
from backend.services.diagnostics_service import DiagnosticsService
from backend.core.security import DEFAULT_ALLOWED_ORIGINS, LocalSessionMiddleware
from backend.services.postgres_database import PostgresDatabase
from backend.services.postgres_services import (
    PostgresAgentTaskStore,
    PostgresCheckpointService,
    PostgresCodeIndexService,
    PostgresConversationService,
    PostgresDiagnosticsService,
    PostgresHistoryService,
    PostgresMemoryService,
)


def build_registry(gateway: ModelGateway, development_agent: DevelopmentAgent) -> AgentRegistry:
    registry = AgentRegistry()
    registry.register(
        AgentMetadata(
            agent_id="sample_agent",
            name="Sample Agent",
            description="Phase 1 gateway proof of concept.",
            status="implemented",
            implementation="backend.agents.sample_agent.SampleAgent",
        ),
        SampleAgent(gateway),
    )
    registry.register(
        AgentMetadata(
            agent_id="A06",
            name="Mantis Development Agent",
            description="Read-only Ask and Plan modes for the Mantis desktop IDE.",
            status="implemented",
            implementation="backend.agents.development.DevelopmentAgent",
        ),
        development_agent,
    )
    planned = [
        ("business_development", "Business Development Agent"),
        ("commercial_estimation", "Commercial Estimation Agent"),
        ("tender_scope", "Tender Scope Agent"),
        ("solution_architect", "Solution Architect Agent"),
        ("ui_ux_design", "UI/UX Design Agent"),
        ("testing_qa", "Testing and QA Agent"),
        ("code_review_security", "Code Review and Security Agent"),
        ("knowledge_brand", "Knowledge and Brand Agent"),
        ("model_router", "Model Router Agent"),
        ("master_architecture", "Master Architecture Agent"),
    ]
    for agent_id, name in planned:
        registry.register(
            AgentMetadata(
                agent_id=agent_id,
                name=name,
                description="Package scaffold only; implementation is planned for a later phase.",
                status="planned",
                implementation=f"backend.agents.{agent_id}",
            )
        )
    return registry


def create_app(
    *, settings: Settings | None = None, gateway: ModelGateway | None = None, conversation_db_path: str | Path | None = None, history_storage_path: str | Path | None = None, diagnostics_path: str | Path | None = None, memory_db_path: str | Path | None = None, agent_task_db_path: str | Path | None = None, code_index_db_path: str | Path | None = None
) -> FastAPI:
    runtime_settings = settings or get_settings()
    database_config = get_database_settings()
    synchronization = (
        runtime_settings.database_synchronization
        if runtime_settings.database_synchronization is not None
        else database_config.synchronization
    )
    postgres = (
        PostgresDatabase(database_config, runtime_settings.database_url)
        if synchronization and database_config.backend == "postgresql"
        else None
    )
    runtime_gateway = gateway or ModelGateway(settings=runtime_settings)
    configured_roots = None
    if runtime_settings.mantis_workspace_roots:
        configured_roots = [root.strip() for root in runtime_settings.mantis_workspace_roots.split(";") if root.strip()]
    workspace_service = WorkspaceService(configured_roots)
    development_agent = DevelopmentAgent(runtime_gateway)
    app = FastAPI(title="AI Agent", version="0.1.0")
    session_token = secrets.token_urlsafe(32)
    allowed_origins = frozenset(
        item.strip()
        for item in (runtime_settings.mantis_allowed_origins or "").replace(",", ";").split(";")
        if item.strip()
    ) or DEFAULT_ALLOWED_ORIGINS
    app.state.session_token = session_token
    app.state.allowed_origins = allowed_origins
    app.add_middleware(
        CORSMiddleware,
        allow_origins=sorted(allowed_origins),
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-Development-Token"],
    )
    app.add_middleware(LocalSessionMiddleware, session_token=session_token, allowed_origins=allowed_origins)
    app.state.settings = runtime_settings
    app.state.gateway = runtime_gateway
    app.state.registry = build_registry(runtime_gateway, development_agent)
    app.state.workspace_service = workspace_service
    app.state.code_runner = CodeRunner(workspace_service)
    app.state.execution_service = ExecutionService(workspace_service)
    app.state.task_service = TaskService(workspace_service)
    app.state.checkpoint_service = (
        PostgresCheckpointService(workspace_service, postgres)
        if postgres
        else CheckpointService(workspace_service)
    )
    app.state.edit_service = EditService(runtime_gateway, workspace_service)
    app.state.git_service = GitService(workspace_service, app.state.checkpoint_service)
    app.state.memory_service = (
        PostgresMemoryService(workspace_service, postgres)
        if postgres
        else MemoryService(workspace_service, memory_db_path)
    )
    app.state.code_index = (
        PostgresCodeIndexService(workspace_service, postgres)
        if postgres
        else CodeIndexService(workspace_service, code_index_db_path)
    )
    app.state.agent_service = AgentService(
        runtime_gateway,
        workspace_service,
        app.state.edit_service,
        app.state.git_service,
        app.state.memory_service,
        PostgresAgentTaskStore(postgres) if postgres else AgentTaskStore(agent_task_db_path),
        app.state.code_index,
    )
    app.state.terminal_service = TerminalService(workspace_service)
    app.state.lsp_service = LspService(workspace_service)
    app.state.context_service = ContextService(workspace_service, app.state.code_index)
    app.state.productivity_service = ProductivityService(workspace_service)
    app.state.history_service = (
        PostgresHistoryService(workspace_service, postgres)
        if postgres
        else HistoryService(workspace_service, history_storage_path)
    )
    app.state.diagnostics_service = (
        PostgresDiagnosticsService(postgres)
        if postgres
        else DiagnosticsService(diagnostics_path)
    )
    app.state.conversation_service = (
        PostgresConversationService(postgres)
        if postgres
        else ConversationService(conversation_db_path)
    )
    app.state.development_agent = development_agent
    app.state.intent_router = IntentRouter(runtime_gateway)
    app.include_router(development_router)

    @app.get("/health", response_model=HealthResponse)
    async def health() -> HealthResponse:
        return HealthResponse(
            status="ok",
            environment=runtime_settings.app_env,
            provider=runtime_settings.model_provider,
        )

    @app.get("/api/v1/session")
    async def session() -> dict[str, str]:
        return {"token": session_token}

    @app.get("/api/v1/models")
    async def models() -> dict:
        catalog = runtime_gateway.catalog
        return {
            "profiles": [
                {
                    "name": name,
                    "model_id": profile.model_id,
                    "provider": profile.provider,
                    "purpose": profile.purpose,
                    "approved": profile.approved and profile.model_id in catalog.approved_models,
                }
                for name, profile in catalog.profiles.items()
            ]
        }

    @app.get("/api/v1/agents")
    async def agents() -> dict:
        return {"agents": [metadata.__dict__ for metadata in app.state.registry.list()]}

    def require_development_access(
        x_development_token: str | None = Header(default=None)
    ) -> None:
        if not x_development_token or not hmac.compare_digest(x_development_token, app.state.session_token):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Development access required")

    @app.post("/api/v1/models/test")
    async def test_model(
        payload: ModelTestRequest,
        _: None = Depends(require_development_access),
    ) -> dict:
        try:
            response = await runtime_gateway.complete(
                [{"role": "user", "content": payload.prompt}], profile=payload.profile, allow_fallback=False
            )
        except FrameworkError as exc:
            error_status = (
                status.HTTP_403_FORBIDDEN
                if getattr(exc, "code", "") == "unauthorized_model"
                else status.HTTP_400_BAD_REQUEST
                if getattr(exc, "code", "") == "configuration_error"
                else status.HTTP_503_SERVICE_UNAVAILABLE
            )
            raise HTTPException(
                status_code=error_status,
                detail={"code": getattr(exc, "code", "model_unavailable"), "message": str(exc)},
            ) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={"code": getattr(exc, "code", "model_unavailable"), "message": str(exc)},
            ) from exc
        return {
            "status": "success",
            "profile": payload.profile,
            "model_used": response.model_used,
            "content": response.content,
            "usage": response.usage.model_dump(),
            "latency_ms": response.latency_ms,
        }

    # The production web build is optional so backend tests and development
    # remain independent of Node. When present, FastAPI serves the same-origin
    # browser application after the API routes have been registered.
    web_dist = PROJECT_ROOT / "frontend" / "mantis" / "dist"
    if web_dist.is_dir() and (web_dist / "index.html").is_file():
        app.mount("/", StaticFiles(directory=web_dist, html=True), name="mantis-web")

    return app


app = create_app()

