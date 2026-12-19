import pytest

from backend.services.context_retention import build_scenarios, verify_scenario


@pytest.mark.parametrize("scenario", build_scenarios(), ids=lambda item: item["scenario"])
def test_context_retention_scenario_preserves_content_protocol_and_scope(scenario):
    result = verify_scenario(scenario)
    assert result["passed"], result
