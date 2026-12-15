from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/v1/usage", tags=["usage"])


class BudgetRequest(BaseModel):
    daily_limit: float = Field(ge=0, le=1_000_000)
    monthly_limit: float = Field(ge=0, le=1_000_000)
    warning_percent: int = Field(default=80, ge=1, le=100)


@router.get("")
async def usage_summary(request: Request):
    return request.app.state.usage_service.summary()


@router.put("/budget")
async def update_usage_budget(payload: BudgetRequest, request: Request):
    return request.app.state.usage_service.update_budget(payload.daily_limit, payload.monthly_limit, payload.warning_percent)
