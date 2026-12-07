"""Minimal FastAPI application for the common agent framework."""

from fastapi import Depends, FastAPI, Header, HTTPException, status

from backend.agents.sample_agent import SampleAgent
from backend.core.agent_registry import AgentMetadata, AgentRegistry
from backend.core.config import Settings, get_settings
from backend.core.exceptions import FrameworkError
from backend.core.schemas import HealthResponse, ModelTestRequest
from backend.providers.model_gateway import ModelGateway


def build_registry(gateway: ModelGateway) -> AgentRegistry:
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
    planned = [
        ("business_development", "Business Development Agent"),
        ("commercial_estimation", "Commercial Estimation Agent"),
        ("tender_scope", "Tender Scope Agent"),
        ("solution_architect", "Solution Architect Agent"),
        ("ui_ux_design", "UI/UX Design Agent"),
        ("development", "Development Agent"),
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
    *, settings: Settings | None = None, gateway: ModelGateway | None = None
) -> FastAPI:
    runtime_settings = settings or get_settings()
    runtime_gateway = gateway or ModelGateway(settings=runtime_settings)
    app = FastAPI(title="AI Agent", version="0.1.0")
    app.state.settings = runtime_settings
    app.state.gateway = runtime_gateway
    app.state.registry = build_registry(runtime_gateway)

    @app.get("/health", response_model=HealthResponse)
    async def health() -> HealthResponse:
        return HealthResponse(
            status="ok",
            environment=runtime_settings.app_env,
            provider=runtime_settings.model_provider,
        )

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
        if runtime_settings.app_env == "development":
            return
        if not runtime_settings.development_api_token or x_development_token != runtime_settings.development_api_token:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Development access required")

    @app.post("/api/v1/models/test")
    async def test_model(
        payload: ModelTestRequest,
        _: None = Depends(require_development_access),
    ) -> dict:
        try:
            response = await runtime_gateway.complete(
                [{"role": "user", "content": payload.prompt}], profile=payload.profile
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

