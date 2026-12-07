import pytest

from backend.agents.sample_agent import SampleAgent


@pytest.mark.asyncio
async def test_sample_agent_executes_through_gateway(mock_gateway):
    response = await SampleAgent(mock_gateway).execute(
        {"task_id": "t1", "agent_id": "sample_agent", "task": "Summarize this"}
    )
    assert response.status == "success"
    assert response.model_used == "qwen/qwen3.8-27b"
    assert mock_gateway.provider.calls[0].model_id == "qwen/qwen3.8-27b"


@pytest.mark.asyncio
async def test_base_agent_normalizes_invalid_request(mock_gateway):
    response = await SampleAgent(mock_gateway).execute({"task": "missing required fields"})
    assert response.status == "error"
    assert response.errors[0].code == "invalid_request"

