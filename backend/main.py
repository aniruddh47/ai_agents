"""Minimal FastAPI application for the common agent framework."""

from fastapi import Depends, FastAPI, Header, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from contextlib import asynccontextmanager
from pathlib import Path
import secrets
import hmac

from backend.agents.development import DevelopmentAgent
from backend.api.development import router as development_router
from backend.api.github import legacy_oauth_router, router as github_router
from backend.api.extensions import router as extensions_router
from backend.api.usage import router as usage_router
from backend.integrations.github import GitHubIntegration
from backend.core.agent_registry import AgentMetadata, AgentRegistry
from backend.core.config import PROJECT_ROOT, Settings, get_settings
from backend.core.exceptions import FrameworkError
from backend.core.schemas import HealthResponse, ModelTestRequest
from backend.providers.model_gateway import ModelGateway
from backend.services.context_service import ContextService
from backend.services.code_index_service import CodeIndexService
from backend.services.memory_service import MemoryService
from backend.agents.development.router import IntentRouter
from backend.services.conversation_service import ConversationService
from backend.services.code_runner import CodeRunner
from backend.services.execution_service import ExecutionService
from backend.services.task_service import TaskService
from backend.services.test_explorer_service import TestExplorerService
from backend.services.live_preview_service import LivePreviewService
from backend.services.developer_tools_service import ApiPlaygroundService, DatabaseConsoleService
from backend.services.debugger_service import DebuggerService
from backend.services.checkpoint_service import CheckpointService
from backend.services.edit_service import EditService
from backend.services.agent_service import AgentService
from backend.services.git_service import GitService
from backend.services.terminal_service import TerminalService
from backend.services.workspace_service import WorkspaceService
from backend.services.lsp_service import LspService
from backend.services.productivity_service import ProductivityService
from backend.services.history_service import HistoryService
from backend.services.diagnostics_service import DiagnosticsService
from backend.services.extension_service import ExtensionService
from backend.services.project_memory_service import ProjectMemoryService
from backend.services.web_research_service import WebResearchService
from backend.services.agent_insights_service import AgentInsightsService
from backend.services.usage_service import UsageService
from backend.services.optimization_service import OptimizationService
from backend.core.security import DEFAULT_ALLOWED_ORIGINS, LocalSessionMiddleware


def build_registry(gateway: ModelGateway, development_agent: DevelopmentAgent) -> AgentRegistry:
    registry = AgentRegistry()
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
    return registry


def create_app(
    *, settings: Settings | None = None, gateway: ModelGateway | None = None, conversation_db_path: str | Path | None = None, run_db_path: str | Path | None = None, history_storage_path: str | Path | None = None, diagnostics_path: str | Path | None = None, memory_db_path: str | Path | None = None, code_index_db_path: str | Path | None = None, extensions_db_path: str | Path | None = None, project_memory_db_path: str | Path | None = None, agent_insights_db_path: str | Path | None = None, usage_db_path: str | Path | None = None, optimization_db_path: str | Path | None = None, app_env: str | None = None, development_api_token: str | None = None
) -> FastAPI:
    runtime_settings = settings or get_settings()
    updates: dict[str, object] = {}
    if app_env is not None:
        updates["app_env"] = app_env
    if development_api_token is not None:
        updates["development_api_token"] = development_api_token
    if updates:
        runtime_settings = runtime_settings.model_copy(update=updates)
    runtime_gateway = gateway or ModelGateway(settings=runtime_settings)
    usage_service = UsageService(usage_db_path, pricing=runtime_settings.model_pricing(), daily_limit=runtime_settings.anthropic_daily_limit_usd, monthly_limit=runtime_settings.anthropic_monthly_limit_usd, warning_percent=runtime_settings.anthropic_warning_percent)
    runtime_gateway.usage_service = usage_service
    configured_roots = None
    if runtime_settings.mantis_workspace_roots:
        configured_roots = [root.strip() for root in runtime_settings.mantis_workspace_roots.split(";") if root.strip()]
    workspace_service = WorkspaceService(configured_roots)
    if runtime_settings.database_backend.lower() == "postgresql":
        from backend.services.postgres_database import PostgresDatabase
        from backend.services.postgres_services import PostgresCodeIndexService, PostgresMemoryService
        database = PostgresDatabase(runtime_settings)
        code_index = PostgresCodeIndexService(workspace_service, database)
        memory_service = PostgresMemoryService(workspace_service, database)
    else:
        code_index = CodeIndexService(workspace_service, code_index_db_path)
        memory_service = MemoryService(workspace_service, memory_db_path)
    optimization_service = OptimizationService(
        workspace_service, code_index, db_path=optimization_db_path,
        max_input_tokens=runtime_settings.token_optimization_max_input_tokens,
        enabled=runtime_settings.token_optimization_enabled,
    )
    runtime_gateway.optimization_service = optimization_service
    development_agent = DevelopmentAgent(runtime_gateway)
    @asynccontextmanager
    async def lifespan(application: FastAPI):
        yield
        await application.state.live_preview.stop_all()

    app = FastAPI(title="AI Agent", version="0.1.0", lifespan=lifespan)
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
        allow_headers=["Content-Type", "X-Development-Token", "X-Mantis-Profile"],
    )
    app.add_middleware(LocalSessionMiddleware, session_token=session_token, allowed_origins=allowed_origins)
    app.state.settings = runtime_settings
    app.state.github = GitHubIntegration(settings=runtime_settings)
    app.state.gateway = runtime_gateway
    app.state.usage_service = usage_service
    app.state.optimization_service = optimization_service
    app.state.registry = build_registry(runtime_gateway, development_agent)
    app.state.workspace_service = workspace_service
    app.state.code_runner = CodeRunner(workspace_service)
    app.state.execution_service = ExecutionService(workspace_service)
    app.state.task_service = TaskService(workspace_service)
    app.state.test_explorer = TestExplorerService(workspace_service)
    app.state.live_preview = LivePreviewService(workspace_service)
    app.state.api_playground = ApiPlaygroundService(workspace_service)
    app.state.database_console = DatabaseConsoleService(workspace_service)
    app.state.debugger_service = DebuggerService(workspace_service)
    app.state.checkpoint_service = CheckpointService(workspace_service)
    app.state.edit_service = EditService(runtime_gateway, workspace_service)
    app.state.git_service = GitService(workspace_service, app.state.checkpoint_service)
    app.state.extensions = ExtensionService(extensions_db_path)
    app.state.project_memory = ProjectMemoryService(project_memory_db_path)
    app.state.agent_insights = AgentInsightsService(agent_insights_db_path)
    app.state.web_research = WebResearchService(search_api_key=runtime_settings.brave_search_api_key)
    app.state.agent_service = AgentService(runtime_gateway, workspace_service, app.state.edit_service, app.state.git_service, app.state.extensions, app.state.web_research, app.state.agent_insights)
    app.state.terminal_service = TerminalService(workspace_service)
    app.state.lsp_service = LspService(workspace_service)
    app.state.code_index_service = code_index
    app.state.memory_service = memory_service
    app.state.context_service = ContextService(workspace_service, code_index, memory_service)
    app.state.productivity_service = ProductivityService(workspace_service)
    app.state.history_service = HistoryService(workspace_service, history_storage_path)
    app.state.diagnostics_service = DiagnosticsService(diagnostics_path)
    app.state.conversation_service = ConversationService(conversation_db_path)
    app.state.development_agent = development_agent
    app.state.intent_router = IntentRouter(runtime_gateway)
    app.include_router(development_router)
    app.include_router(github_router)
    app.include_router(extensions_router)
    app.include_router(usage_router)
    app.include_router(legacy_oauth_router)

    @app.get("/health", response_model=HealthResponse)
    async def health() -> HealthResponse:
        return HealthResponse(
            status="ok",
            environment=runtime_settings.app_env,
            provider=runtime_gateway.provider_name,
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

