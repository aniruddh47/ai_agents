import pytest

from backend.services.context_retention import (
    build_long_history_scenarios, build_scenarios, verify_long_history_scenario, verify_scenario,
)


@pytest.mark.parametrize("scenario", build_scenarios(), ids=lambda item: item["scenario"])
def test_context_retention_scenario_preserves_content_protocol_and_scope(scenario):
    result = verify_scenario(scenario)
    assert result["passed"], result


@pytest.mark.parametrize("scenario", build_long_history_scenarios(), ids=lambda item: item["scenario"])
def test_long_history_retention_scenario_preserves_requirements_diagnostics_and_protocol(scenario):
    result = verify_long_history_scenario(scenario)
    assert result["passed"], result
