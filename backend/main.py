"""Minimal FastAPI application for the common agent framework."""

from fastapi import Depends, FastAPI, Header, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from pathlib import Path
import logging
import secrets
import hmac
import tempfile
import os
import uuid
from datetime import datetime, timezone

from backend.agents.development import DevelopmentAgent
from backend.api.development import router as development_router
from backend.agents.sample_agent import SampleAgent
from backend.core.agent_registry import AgentMetadata, AgentRegistry
from backend.core.config import Settings, get_model_catalog, get_settings
from backend.core.exceptions import FrameworkError
from backend.core.schemas import HealthResponse, ModelTestRequest
from backend.providers.model_gateway import ModelGateway
from backend.providers.mock_provider import MockProvider
from backend.services.context_service import ContextService
from backend.services.code_index_service import CodeIndexService
from backend.services.workspace_index_coordinator import WorkspaceIndexCoordinator
from backend.agents.development.router import IntentRouter
from backend.services.conversation_service import ConversationService
from backend.services.code_runner import CodeRunner
from backend.services.execution_service import ExecutionService
from backend.services.agent_execution_service import AgentExecutionService, AgentExecutionStore
from backend.services.task_service import TaskService
from backend.services.checkpoint_service import CheckpointService
from backend.services.edit_service import EditService
from backend.services.edit_proposal_store import EditProposalStore
from backend.services.agent_service import AgentService
from backend.services.agent_task_store import AgentTaskStore
from backend.services.run_store import RunStore
from backend.services.run_workspace import RunWorkspaceManager
from backend.services.git_service import GitService
from backend.services.terminal_service import TerminalService
from backend.services.workspace_service import WorkspaceService
from backend.services.lsp_service import LspService
from backend.services.debugger_service import DebuggerService
from backend.services.test_explorer_service import TestExplorerService
from backend.services.autonomous_testing_service import AutonomousTestingService
from backend.services.productivity_service import ProductivityService
from backend.services.history_service import HistoryService
from backend.services.memory_service import MemoryService
from backend.services.agent_task_store import AgentTaskStore
from backend.services.code_index_service import CodeIndexService
from backend.services.diagnostics_service import DiagnosticsService
from backend.services.memory_service import MemoryService
from backend.services.optimization_metrics import OptimizationMetrics
from backend.services.planning_service import PlanningService, PlanningStore
from backend.services.postgres_database import PostgresDatabase
from backend.services.postgres_services import PostgresCodeIndexService, PostgresMemoryService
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


logger = logging.getLogger(__name__)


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
    *, settings: Settings | None = None, gateway: ModelGateway | None = None, conversation_db_path: str | Path | None = None, agent_task_db_path: str | Path | None = None, run_db_path: str | Path | None = None, checkpoint_storage_path: str | Path | None = None, edit_proposal_db_path: str | Path | None = None, history_storage_path: str | Path | None = None, diagnostics_path: str | Path | None = None, memory_db_path: str | Path | None = None, code_index_db_path: str | Path | None = None, planning_db_path: str | Path | None = None, agent_execution_db_path: str | Path | None = None, workspace_identity_path: str | Path | None = None, worker_mode: bool | None = None
) -> FastAPI:
    runtime_settings = settings or get_settings()
    runtime_settings.validate_database_requirement()
    # Extension-managed offline sessions must use the deterministic provider in
    # the main API process as well as worker processes. This is opt-in and does
    # not alter normal configured-provider startup.
    runtime_gateway = gateway or (
        ModelGateway(MockProvider(), settings=runtime_settings, catalog=get_model_catalog())
        if os.environ.get("MANTIS_OFFLINE_MODE") == "1"
        else ModelGateway(settings=runtime_settings)
    )
    postgres = PostgresDatabase(runtime_settings) if runtime_settings.database_backend == "postgresql" else None
    configured_roots = None
    if runtime_settings.mantis_workspace_roots:
        configured_roots = [root.strip() for root in runtime_settings.mantis_workspace_roots.split(";") if root.strip()]
    if workspace_identity_path is None:
        workspace_identity_path = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Mantis" / "workspace-identities.json"
    workspace_service = WorkspaceService(configured_roots, workspace_identity_path)
    development_agent = DevelopmentAgent(runtime_gateway)
    app = FastAPI(title="AI Agent", version="0.1.0")
    session_token = secrets.token_urlsafe(32)
    runtime_instance_id = os.environ.get("MANTIS_RUNTIME_INSTANCE_ID") or str(uuid.uuid4())
    protocol_version = os.environ.get("MANTIS_RUNTIME_PROTOCOL_VERSION", "1")
    allowed_origins = frozenset(
        item.strip()
        for item in (runtime_settings.mantis_allowed_origins or "").replace(",", ";").split(";")
        if item.strip()
    ) or DEFAULT_ALLOWED_ORIGINS
    app.state.session_token = session_token
    app.state.runtime_instance_id = runtime_instance_id
    app.state.protocol_version = protocol_version
    app.state.runtime_started_at = datetime.now(timezone.utc).isoformat()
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
    optimization_metrics = OptimizationMetrics()
    runtime_gateway.optimization_metrics = optimization_metrics
    app.state.optimization_metrics = optimization_metrics
    app.state.model_router = getattr(runtime_gateway, "model_router", None)
    app.state.spending_manager = getattr(runtime_gateway, "spending_manager", None)
    app.state.registry = build_registry(runtime_gateway, development_agent)
    app.state.workspace_service = workspace_service
    app.state.code_runner = CodeRunner(workspace_service)
    app.state.execution_service = ExecutionService(workspace_service)
    app.state.task_service = TaskService(workspace_service)
    app.state.checkpoint_service = CheckpointService(workspace_service, checkpoint_storage_path)
    if edit_proposal_db_path is None:
        if gateway is not None:
            edit_proposal_db_path = ":memory:"
        else:
            preferred_path = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Mantis" / "edit-proposals.sqlite3"
            try:
                app.state.edit_service = EditService(runtime_gateway, workspace_service, EditProposalStore(preferred_path))
            except OSError:
                # Match CheckpointService's app-local fallback for managed
                # environments where LocalAppData is not writable. Keep a
                # stable filename so proposals survive ordinary restarts.
                fallback_path = Path(tempfile.gettempdir()) / "Mantis" / "edit-proposals.sqlite3"
                app.state.edit_service = EditService(runtime_gateway, workspace_service, EditProposalStore(fallback_path))
    if not hasattr(app.state, "edit_service"):
        app.state.edit_service = EditService(runtime_gateway, workspace_service, EditProposalStore(edit_proposal_db_path))
    app.state.git_service = GitService(workspace_service, app.state.checkpoint_service)
    code_index = PostgresCodeIndexService(workspace_service, postgres) if postgres else CodeIndexService(workspace_service, code_index_db_path)
    memory_service = PostgresMemoryService(workspace_service, postgres) if postgres else MemoryService(workspace_service, memory_db_path)
    # Injected gateways are used by deterministic tests. Keep their run
    # journals isolated unless a test explicitly supplies a database path;
    # production uses the durable default below.
    if gateway is not None and run_db_path is None:
        run_db_path = Path(tempfile.gettempdir()) / f"mantis-test-runs-{secrets.token_hex(8)}.sqlite3"
    worker_mode = bool(
        getattr(runtime_gateway, "is_live_provider", False)
        and (runtime_settings.development_agent_provider != "anthropic" or runtime_settings.anthropic_live_calls_enabled)
    ) if worker_mode is None else worker_mode
    run_workspace_manager = RunWorkspaceManager(
        (Path(str(run_db_path) + ".runs")) if run_db_path is not None else None
    )
    app.state.agent_service = AgentService(
        runtime_gateway,
        workspace_service,
        app.state.edit_service,
        app.state.git_service,
        AgentTaskStore(agent_task_db_path),
        RunStore(run_db_path),
        worker_mode=worker_mode,
        run_workspace_manager=run_workspace_manager,
        code_index=code_index,
        memory_service=memory_service,
    )
    app.state.terminal_service = TerminalService(workspace_service)
    app.state.lsp_service = LspService(workspace_service)
    # These services are extension-facing capabilities: the VS Code client
    # can use Test Explorer over HTTP and Python debugging over DAP/WebSocket.
    # They remain workspace-scoped and do not alter the existing agent loop.
    app.state.test_explorer = TestExplorerService(workspace_service)
    app.state.autonomous_testing = AutonomousTestingService(
        workspace_service,
        app.state.test_explorer,
        app.state.edit_service,
        runtime_gateway,
        execution_active=lambda workspace_id: any(
            record.workspace_id == workspace_id
            and record.status in {"PENDING", "READY", "RUNNING", "WAITING_FOR_APPROVAL", "PAUSED"}
            for record in app.state.agent_execution_store.list(workspace_id=workspace_id)
        ),
    )
    app.state.debugger_service = DebuggerService(workspace_service)
    app.state.code_index = code_index
    app.state.index_coordinator = WorkspaceIndexCoordinator(workspace_service, code_index)
    app.state.memory_service = memory_service
    app.state.context_service = ContextService(workspace_service, app.state.code_index, optimization_metrics)
    app.state.context_service.set_memory_service(app.state.memory_service)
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
    if gateway is not None and planning_db_path is None:
        planning_db_path = Path(tempfile.gettempdir()) / f"mantis-test-plans-{secrets.token_hex(8)}.sqlite3"
    app.state.planning_store = PlanningStore(planning_db_path)
    app.state.planning_service = PlanningService(
        workspace_service,
        app.state.context_service,
        app.state.intent_router,
        app.state.agent_service.loop,
        app.state.conversation_service,
        app.state.planning_store,
    )
    if gateway is not None and agent_execution_db_path is None:
        agent_execution_db_path = Path(tempfile.gettempdir()) / f"mantis-test-executions-{secrets.token_hex(8)}.sqlite3"
    app.state.agent_execution_store = AgentExecutionStore(agent_execution_db_path)
    persisted_scope_candidates: list[tuple[str | Path, str]] = []
    for plan in app.state.planning_store.list():
        if plan.workspace_path and plan.workspace_id:
            persisted_scope_candidates.append((plan.workspace_path, plan.workspace_id))
    for record in app.state.agent_execution_store.list():
        if record.workspace_path and record.workspace_id:
            persisted_scope_candidates.append((record.workspace_path, record.workspace_id))
    app.state.workspace_service.restore_persisted_identities(persisted_scope_candidates)
    app.state.agent_execution_service = AgentExecutionService(
        workspace_service,
        app.state.context_service,
        app.state.planning_service,
        app.state.agent_service.loop,
        app.state.edit_service,
        app.state.agent_execution_store,
        checkpoint_service=app.state.checkpoint_service,
        execution_engine=runtime_settings.agent_execution_engine,
    )
    app.state.startup_ready = False
    app.include_router(development_router)

    @app.on_event("startup")
    async def start_agent_supervisor() -> None:
        logger.info(
            "Mantis backend startup: agent execution engine=%s config_source=%s",
            runtime_settings.agent_execution_engine,
            Settings.model_config.get("env_file"),
        )
        app.state.agent_service.startup()
        app.state.startup_ready = True
        # Health checks are network operations. Keep automated/offline startup
        # deterministic; production launchers can opt in explicitly.
        if os.environ.get("MANTIS_STARTUP_HEALTH_CHECK") == "1" and runtime_gateway.is_live_provider and runtime_settings.anthropic_live_calls_enabled and runtime_settings.is_live_provider_configured:
            app.state.model_health = await runtime_gateway.health_check(force=True)

    @app.on_event("shutdown")
    async def stop_agent_supervisor() -> None:
        await app.state.index_coordinator.shutdown()
        await app.state.agent_service.shutdown()
        app.state.agent_execution_service.close()
        app.state.planning_service.close()

    @app.get("/health", response_model=HealthResponse)
    async def health() -> HealthResponse:
        return HealthResponse(
            status="ok",
            environment=runtime_settings.app_env,
            # Report the effective adapter. Offline extension sessions use
            # MockProvider even though the configured production provider
            # remains Anthropic.
            provider=runtime_gateway.provider_name,
            runtime_instance_id=runtime_instance_id,
            protocol_version=protocol_version,
            backend_version=app.version,
            offline_mode=runtime_gateway.provider_name == "mock",
            database_backend=runtime_settings.database_backend,
            agent_execution_engine=runtime_settings.agent_execution_engine,
        )

    @app.get("/")
    async def root_metadata() -> dict[str, str | bool]:
        """Return backend metadata for local clients.

        The browser IDE was retired in favour of the VS Code extension.  Keep
        a lightweight root response for health probes and operators without
        coupling backend startup to a frontend build directory.
        """
        return {
            "application": "Mantis",
            "status": "ok",
            "client": "vscode-extension",
            "provider": runtime_gateway.provider_name,
            "offline_mode": runtime_gateway.provider_name == "mock",
            "database_backend": runtime_settings.database_backend,
            "agent_execution_engine": runtime_settings.agent_execution_engine,
        }

    @app.get("/health/live")
    async def live_health() -> dict[str, str]:
        """Cheap process liveness probe; never touches workspace or provider state."""
        return {"status": "ok", "service": "mantis", "provider": runtime_gateway.provider_name, "runtime_instance_id": runtime_instance_id, "protocol_version": protocol_version}

    @app.get("/health/ready")
    async def ready_health() -> dict[str, str]:
        """Readiness reflects startup initialization, not background indexing."""
        if not app.state.startup_ready:
            raise HTTPException(status_code=503, detail={"code": "startup_incomplete", "message": "Mantis startup is still in progress."})
        return {"status": "ready", "service": "mantis", "provider": runtime_gateway.provider_name, "runtime_instance_id": runtime_instance_id, "protocol_version": protocol_version}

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
                    "alias": profile.alias or name,
                    "model_id": profile.model_id,
                    "provider": profile.provider,
                    "display_name": profile.display_name or name.title(),
                    "family": profile.family,
                    "purpose": profile.purpose,
                    "context_capacity": profile.context_capacity,
                    "max_output_tokens": profile.max_output_tokens,
                    "supports_streaming": profile.supports_streaming,
                    "supports_tools": profile.supports_tools,
                    "supports_vision": profile.supports_vision,
                    "supports_json": profile.supports_json,
                    "supports_reasoning": profile.supports_reasoning,
                    "pricing": {
                        "input_per_mtok": str(profile.input_price_per_mtok),
                        "output_per_mtok": str(profile.output_price_per_mtok),
                        "cache_creation_per_mtok": str(profile.cache_creation_price_per_mtok),
                        "cache_read_per_mtok": str(profile.cache_read_price_per_mtok),
                    },
                    "approved": profile.approved and profile.model_id in catalog.approved_models,
                }
                for name, profile in catalog.profiles.items()
            ],
            "provider": runtime_settings.development_agent_provider,
            "live_calls_enabled": runtime_settings.anthropic_live_calls_enabled,
            "routing_mode": runtime_settings.anthropic_model_routing,
            "spending": runtime_gateway.spending_manager.snapshot() if hasattr(runtime_gateway, "spending_manager") else {},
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
                [{"role": "user", "content": payload.prompt}], profile=payload.profile, allow_fallback=True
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

    return app


app = create_app()

