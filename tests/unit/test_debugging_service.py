import json
from pathlib import Path

from backend.services.debugging_service import DebuggingEngine, parse_diagnostics, parse_test_summary


SCENARIOS = json.loads((Path(__file__).parents[1] / "evals" / "phase08_debugging_scenarios.json").read_text(encoding="utf-8"))


def test_phase08_has_at_least_40_meaningful_scenarios():
    assert len(SCENARIOS) >= 40
    assert len({item["id"] for item in SCENARIOS}) == len(SCENARIOS)


def test_diagnostic_scenarios_are_parsed_without_provider_calls():
    for item in SCENARIOS:
        if item["kind"] not in {"diagnostic", "test_failure", "runtime", "network", "build", "dependency", "permission", "timeout", "config", "checkpoint", "tool", "verification", "lifecycle"}:
            continue
        diagnostics = parse_diagnostics(item["output"], command=[], exit_code=1)
        assert diagnostics, item["id"]
        assert diagnostics[0].category == item["category"], item["id"]


def test_python_traceback_keeps_location_symbol_and_redacts_secrets():
    diagnostics = parse_diagnostics(
        "Traceback (most recent call last):\n  File \"auth.py\", line 42, in login\n"
        "TypeError: token=sk-super-secret-value is invalid",
        command=["pytest", "tests/test_auth.py"],
        exit_code=1,
    )
    assert diagnostics[0].path == "auth.py"
    assert diagnostics[0].line == 42
    assert diagnostics[0].symbol == "login"
    assert "sk-super" not in diagnostics[0].message
    assert diagnostics[0].category == "type_error"


def test_test_summary_is_deterministic():
    assert parse_test_summary("2 failed, 98 passed, 1 skipped") == {"passed": 98, "failed": 2, "errors": 0, "skipped": 1, "warnings": 0}


def test_debugging_engine_tracks_baseline_new_errors_and_root_cause():
    engine = DebuggingEngine()
    state = engine.begin(file_hashes={"app.py": "before"}, checkpoint_id="cp-1")
    engine.record_verification(state, command=["pytest"], exit_code=1, stderr='File "app.py", line 4\nAssertionError: expected 2 got 1')
    assert state["stage"] == "diagnosed"
    assert state["diagnostics"][0]["baseline_status"] == "new"
    assert state["primary_diagnostic_id"]
    assert state["confirmed_root_cause"]
    assert state["checkpoint_available"] is True


def test_correction_attempt_is_approval_bound_and_verifies_success():
    engine = DebuggingEngine()
    state = engine.begin()
    engine.record_verification(state, command=["pytest"], exit_code=1, stderr="AssertionError: wrong output")
    diagnostic = state["diagnostics"][0]
    engine.record_correction(
        state,
        diagnostic_id=diagnostic["error_id"],
        root_cause="incorrect calculation",
        affected_files=["calculator.py"],
        intended_outcome="return the expected total",
        verification_method=["pytest", "tests/test_calculator.py"],
        patch_fingerprint="patch-1",
    )
    assert state["stage"] == "correction_proposed"
    assert state["correction_history"][0]["approval_state"] == "pending"
    engine.complete_correction(state, patch_fingerprint="patch-1", applied=True, verification_passed=True)
    assert state["stage"] == "verified"
    assert state["remaining_failures"] == []


def test_identical_correction_is_bounded_after_two_failures():
    engine = DebuggingEngine()
    state = engine.begin()
    engine.record_verification(state, command=["pytest"], exit_code=1, stderr="AssertionError: wrong output")
    diagnostic = state["diagnostics"][0]
    for _ in range(2):
        engine.record_correction(state, diagnostic_id=diagnostic["error_id"], root_cause="same", affected_files=["x.py"], intended_outcome="fix", verification_method=["pytest"], patch_fingerprint="same-patch", approval_state="approved", application_state="applied")
        engine.complete_correction(state, patch_fingerprint="same-patch", applied=True, verification_passed=False, verification_output="still failing")
    allowed, reason = engine.can_attempt(state, patch_fingerprint="same-patch")
    assert allowed is False
    assert "identical" in reason.lower() or state["stage"] == "retry_exhausted"


def test_sensitive_diagnostic_output_is_redacted_before_persistence():
    state = DebuggingEngine().begin()
    DebuggingEngine().record_verification(state, command=["pytest"], exit_code=1, stderr="Error: api_key=secret-value")
    serialized = json.dumps(state)
    assert "secret-value" not in serialized
