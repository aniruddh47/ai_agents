import pytest
from pydantic import ValidationError

from backend.core.schemas import AgentResponse, TaskRequest


def test_task_request_has_standard_fields():
    request = TaskRequest(task_id="t1", agent_id="sample_agent", task="hello")
    assert request.priority == "normal"
    assert request.input_data == {}


def test_task_request_rejects_unknown_fields():
    with pytest.raises(ValidationError):
        TaskRequest(task_id="t1", agent_id="sample_agent", task="hello", unknown="bad")


def test_agent_response_validates_status_and_execution_time():
    response = AgentResponse(task_id="t1", agent_id="sample_agent", status="success", execution_time=0)
    assert response.errors == []

