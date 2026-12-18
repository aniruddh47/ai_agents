import sqlite3
import subprocess
import asyncio
from types import SimpleNamespace
import pytest

from backend.core.config import ModelProfile
from backend.core.schemas import TokenUsage
from backend.core.config import Settings, get_model_catalog
from backend.providers.mock_provider import MockProvider
from backend.providers.model_gateway import ModelGateway
from backend.main import create_app
from backend.services.code_index_service import CodeIndexService
from backend.services.optimization_service import OptimizationService, _hashed_vector, estimate_tokens
from backend.services.workspace_service import WorkspaceService


def _workspace(tmp_path):
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    index = CodeIndexService(workspace, tmp_path / "index.sqlite3")
    return workspace, workspace_id, index


def test_dynamic_retrieval_selects_relevant_workspace_snippets_only(tmp_path):
    (tmp_path / "auth.py").write_text("def validate_token(token):\n    return token == 'ok'\n", encoding="utf-8")
    (tmp_path / "billing.py").write_text("def calculate_invoice(items):\n    return sum(items)\n", encoding="utf-8")
    workspace, workspace_id, index = _workspace(tmp_path)
    index.refresh(workspace_id)
    service = OptimizationService(workspace, index, db_path=tmp_path / "optimization.sqlite3")
    messages, metrics = service.prepare(
        [{"role": "system", "content": "Be precise."}, {"role": "user", "content": "Debug token validation."}],
        task="Debug token validation", workspace_id=workspace_id,
    )
    joined = "\n".join(str(item.get("content", "")) for item in messages)
    assert "validate_token" in joined
    assert "calculate_invoice" not in joined
    assert metrics["retrieved_chunks"] == 1
    with sqlite3.connect(service.db_path) as db:
        indexed_embeddings = db.execute("SELECT COUNT(*) FROM optimization_embeddings").fetchone()[0]
    assert indexed_embeddings == 2
    service.prepare(
        [{"role": "system", "content": "Be precise."}, {"role": "user", "content": "Debug token validation."}],
        task="Debug token validation", workspace_id=workspace_id,
    )
    with sqlite3.connect(service.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM optimization_embeddings").fetchone()[0] == indexed_embeddings


def test_request_refresh_picks_up_non_git_file_changes_before_retrieval(tmp_path):
    source = tmp_path / "auth.py"
    source.write_text("def validate_token():\n    return 'old'\n", encoding="utf-8")
    workspace, workspace_id, index = _workspace(tmp_path)
    index.refresh(workspace_id)
    service = OptimizationService(workspace, index, db_path=tmp_path / "optimization.sqlite3")
    request = [{"role": "system", "content": "Be precise."}, {"role": "user", "content": "Explain token validation"}]
    first, _ = service.prepare(request, task="Explain token validation", workspace_id=workspace_id)
    assert "old" in str(first)
    source.write_text("def validate_token():\n    return 'new'\n", encoding="utf-8")
    second, _ = service.prepare(request, task="Explain token validation", workspace_id=workspace_id)
    assert "new" in str(second) and "return 'old'" not in str(second)


def test_broad_project_request_gets_compact_structure_and_entrypoint_context(tmp_path):
    (tmp_path / "README.md").write_text("Project documentation", encoding="utf-8")
    (tmp_path / "main.py").write_text("from backend.app import create_app\n", encoding="utf-8")
    (tmp_path / "unrelated.py").write_text("def unrelated():\n    return 1\n", encoding="utf-8")
    workspace, workspace_id, index = _workspace(tmp_path)
    index.refresh(workspace_id)
    service = OptimizationService(workspace, index, db_path=tmp_path / "optimization.sqlite3")
    messages, _ = service.prepare(
        [{"role": "system", "content": "Be accurate."}, {"role": "user", "content": "Explain the architecture and main entry points."}],
        task="Explain the architecture and main entry points.", workspace_id=workspace_id,
    )
    joined = str(messages)
    assert "PROJECT OVERVIEW" in joined
    assert "README.md" in joined and "main.py" in joined


def test_local_lexical_hash_vectors_rank_shared_terms_without_claiming_semantics():
    first = _hashed_vector("validate authentication token")
    related = _hashed_vector("token authentication validation")
    unrelated = _hashed_vector("invoice shipping warehouse")
    similarity = lambda a, b: sum(x * y for x, y in zip(a, b))
    assert similarity(first, related) > similarity(first, unrelated)


def test_optional_local_semantic_encoder_is_used_when_available(tmp_path):
    class LocalEncoder:
        def encode(self, texts, **kwargs):
            assert kwargs["normalize_embeddings"] is True
            return [[1.0, 0.0] if "auth" in text else [0.0, 1.0] for text in texts]

    service = OptimizationService(db_path=tmp_path / "embeddings.sqlite3")
    service._local_embedding_model = LocalEncoder()
    service._local_embedding_checked = True
    service._embedding_model_key = "sentence-transformers:test"
    assert service._embedding("authentication") == [1.0, 0.0]
    assert service._embedding("warehouse") == [0.0, 1.0]


def test_missing_optional_local_model_falls_back_to_lexical_retrieval(tmp_path, monkeypatch):
    monkeypatch.setenv("MANTIS_LOCAL_EMBEDDING_MODEL", str(tmp_path / "missing-model"))
    service = OptimizationService(db_path=tmp_path / "embeddings.sqlite3")
    assert service._get_local_embedding_model() is None
    assert service._embedding_model_key == "lexical-hash-v1"
    assert service._embedding("authentication") == _hashed_vector("authentication")


def test_conversation_compression_keeps_recent_turns_and_older_requirements():
    messages = [{"role": "system", "content": "System."}, {"role": "user", "content": "Requirement: keep public API stable."}]
    messages.extend({"role": "user" if i % 2 == 0 else "assistant", "content": f"turn-{i}"} for i in range(20))
    compacted = OptimizationService._compress_history(messages)
    assert compacted[0]["role"] == "system"
    assert compacted[0]["content"] == "System."
    assert any("public API stable" in item["content"] for item in compacted[1:])
    assert all(item["role"] != "system" for item in compacted[1:])
    assert compacted[-1]["content"] == "turn-19"
    assert len(compacted) < len(messages)


def test_token_budget_drops_old_complete_messages_without_cutting_latest_turn():
    service = OptimizationService(max_input_tokens=4_000, db_path=":memory:")
    messages = [{"role": "system", "content": "System."}]
    messages.extend({"role": "user", "content": f"old-{i} " + "x" * 1_000} for i in range(20))
    messages.append({"role": "user", "content": "latest request"})
    profile = ModelProfile(name="small", model_id="small", context_capacity=6_000, max_output_tokens=1_000, purpose="test")
    optimized = service._fit_budget(messages, None, profile)
    assert optimized[-1]["content"] == "latest request"
    assert estimate_tokens(optimized) <= 4_000


def test_token_budget_never_drops_or_truncates_oversized_latest_request():
    service = OptimizationService(max_input_tokens=4_000, db_path=":memory:")
    latest = "Fix this exact requirement and preserve path src/important.py: " + "x" * 18_000
    messages = [{"role": "system", "content": "Original system instructions stay exactly unchanged."},
                {"role": "user", "content": "old request"}, {"role": "assistant", "content": "old answer"},
                {"role": "user", "content": latest}]
    profile = ModelProfile(name="small", model_id="small", context_capacity=6_000, max_output_tokens=1_000, purpose="test")
    optimized = service._fit_budget(messages, None, profile)
    assert optimized == messages
    assert optimized[0]["content"] == "Original system instructions stay exactly unchanged."
    assert optimized[-1]["content"] == latest


def test_gateway_rejects_unfit_latest_turn_without_cutting_it():
    from backend.core.exceptions import ProviderError
    gateway = ModelGateway(MockProvider(), settings=Settings(), catalog=get_model_catalog())
    profile = ModelProfile(name="small", model_id="small", context_capacity=5_000,
                           max_output_tokens=1_000, purpose="test")
    with pytest.raises(ProviderError) as raised:
        gateway._check_budget(profile, [{"role": "user", "content": "important " + "x" * 20_000}], 1_000)
    assert raised.value.code == "request_too_large"


def test_ast_index_chunks_python_definitions_with_import_context(tmp_path):
    source = "from pathlib import Path\n\ndef read_config(path):\n    return Path(path).read_text()\n\nclass Service:\n    def run(self):\n        return read_config('x')\n"
    (tmp_path / "service.py").write_text(source, encoding="utf-8")
    workspace, workspace_id, index = _workspace(tmp_path)
    index.refresh(workspace_id)
    chunks = index.context_chunks(workspace_id, "read_config service", limit=5)
    assert chunks
    assert any("from pathlib import Path" in item["content"] and "def read_config" in item["content"] for item in chunks)
    assert all(item["line_start"] > 0 and item["line_end"] >= item["line_start"] for item in chunks)


def test_typescript_compiler_ast_indexes_symbols_and_import_aware_chunks(tmp_path):
    source = "import { useState } from 'react';\n\nexport interface Props { value: string }\n\nexport function Card(props: Props) {\n  const [open, setOpen] = useState(false);\n  return <button onClick={() => setOpen(!open)}>{props.value}</button>;\n}\n\nexport const helper = (value: string) => value.trim();\n"
    (tmp_path / "Card.tsx").write_text(source, encoding="utf-8")
    workspace, workspace_id, index = _workspace(tmp_path)
    index.refresh(workspace_id)
    symbols = index.symbols(workspace_id, path="Card.tsx")
    assert {item["name"] for item in symbols} >= {"Props", "Card", "helper"}
    chunks = index.context_chunks(workspace_id, "Card button component", limit=6)
    assert any("import { useState }" in item["content"] and "function Card" in item["content"] for item in chunks)
    helper_chunks = index.context_chunks(workspace_id, "helper trim value", limit=3)
    assert any("helper" in item["content"] for item in helper_chunks)


def test_project_explanation_cache_uses_current_file_hash_and_skips_edits(tmp_path):
    source = tmp_path / "auth.py"
    source.write_text("def validate():\n    return True\n", encoding="utf-8")
    workspace, workspace_id, index = _workspace(tmp_path)
    service = OptimizationService(workspace, index, db_path=tmp_path / "optimization.sqlite3")
    messages = [{"role": "user", "content": "Explain this function\n\nRELEVANT LOCAL CODE:\nFILE: auth.py:1-2\ndef validate():\n    return True"}]
    first = service.response_cache_key(messages, profile="general", model_id="model", workspace_id=workspace_id, user_key="alice")
    assert first
    different_output = service.response_cache_key(messages, profile="general", model_id="model", workspace_id=workspace_id, user_key="alice", max_tokens=100)
    different_format = service.response_cache_key(messages, profile="general", model_id="model", workspace_id=workspace_id, user_key="alice", response_format={"type": "json_object"})
    assert different_output and different_format and different_output != first and different_format != first
    source.write_text("def validate():\n    return False\n", encoding="utf-8")
    second = service.response_cache_key(messages, profile="general", model_id="model", workspace_id=workspace_id, user_key="alice")
    assert second and second != first
    edit = [{"role": "user", "content": "Explain how to modify this function"}]
    assert service.response_cache_key(edit, profile="general", model_id="model") is None


def test_git_diff_uses_fresh_workspace_state_and_handles_non_git_folders(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "Mantis Test"], cwd=root, check=True)
    (root / "auth.py").write_text("def login():\n    return False\n", encoding="utf-8")
    subprocess.run(["git", "add", "auth.py"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "base"], cwd=root, check=True)
    (root / "auth.py").write_text("def login():\n    return True\n", encoding="utf-8")
    changed = OptimizationService._current_changed_paths(root)
    diff = OptimizationService._relevant_diff(root, "fix login", changed)
    assert changed == ["auth.py"]
    assert "return True" in diff
    assert OptimizationService._current_changed_paths(tmp_path) == []


def test_git_change_detection_includes_untracked_files(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True)
    (root / "base.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "base.py"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "base"], cwd=root, check=True)
    (root / "new_feature.py").write_text("def new_feature():\n    return 'fresh'\n", encoding="utf-8")
    changed = OptimizationService._current_changed_paths(root)
    diff = OptimizationService._relevant_diff(root, "new feature", changed)
    assert "new_feature.py" in changed
    assert "return 'fresh'" in diff


def test_local_python_error_analysis_reports_syntax_without_execution(tmp_path):
    (tmp_path / "broken.py").write_text("def broken(:\n    pass\n", encoding="utf-8")
    workspace, workspace_id, index = _workspace(tmp_path)
    service = OptimizationService(workspace, index, db_path=tmp_path / "optimization.sqlite3")
    findings = service._python_syntax_findings(workspace_id, ["broken.py"], "debug this syntax error")
    assert findings and findings[0].startswith("broken.py:")


def test_local_error_analysis_checks_relevant_non_git_files(tmp_path):
    (tmp_path / "auth.py").write_text("def validate_token(:\n    pass\n", encoding="utf-8")
    workspace, workspace_id, index = _workspace(tmp_path)
    index.refresh(workspace_id)
    service = OptimizationService(workspace, index, db_path=tmp_path / "optimization.sqlite3")
    messages, _ = service.prepare(
        [{"role": "system", "content": "Debug accurately."}, {"role": "user", "content": "Debug token validation syntax error"}],
        task="Debug token validation syntax error", workspace_id=workspace_id,
    )
    assert "auth.py:" in str(messages)


def test_local_typescript_parser_reports_syntax_without_running_project_code(tmp_path):
    (tmp_path / "broken.ts").write_text("export const answer: number = ;\n", encoding="utf-8")
    workspace, workspace_id, index = _workspace(tmp_path)
    service = OptimizationService(workspace, index, db_path=tmp_path / "optimization.sqlite3")
    findings = service._typescript_syntax_findings(workspace_id, ["broken.ts"], "debug this syntax error")
    assert findings and findings[0].startswith("broken.ts:")


def test_response_cache_is_scoped_and_stats_store_no_prompt_text(tmp_path):
    service = OptimizationService(db_path=tmp_path / "optimization.sqlite3")
    one = service.scope_cache_key("base", workspace_id="workspace-a", user_key="alice")
    assert one != service.scope_cache_key("base", workspace_id="workspace-b", user_key="alice")
    assert one != service.scope_cache_key("base", workspace_id="workspace-a", user_key="bob")
    service.put_response(one, content="safe answer", model="model-a", usage=TokenUsage(prompt_tokens=10))
    assert service.get_response(one)["content"] == "safe answer"
    service.record({"user_key": "alice", "workspace_id": "workspace-a", "estimated_input_tokens": 12}, model="model-a", usage=TokenUsage(prompt_tokens=10, completion_tokens=4, cache_read_tokens=2))
    service.mark_validation("workspace-a", "passed")
    summary = service.summary()
    assert summary["input_tokens"] == 10
    assert summary["cache_read_tokens"] == 2
    with sqlite3.connect(service.db_path) as db:
        stored = " ".join(str(value) for row in db.execute("SELECT * FROM optimization_events") for value in row)
    assert "source code" not in stored and "alice" not in stored


def test_usage_pricing_uses_every_configured_anthropic_model():
    prices = Settings().model_pricing()
    assert prices["claude-haiku-5-5"]["input"] > 0
    assert prices["claude-sonnet-5-5"]["cache_read"] > 0
    assert prices["claude-opus-5-5"]["output"] > 0


def test_persistent_safe_response_cache_avoids_second_provider_call(tmp_path):
    service = OptimizationService(db_path=tmp_path / "optimization.sqlite3")
    first_provider = MockProvider()
    first_gateway = ModelGateway(first_provider, settings=Settings(), catalog=get_model_catalog())
    first_gateway.optimization_service = service
    asyncio.run(first_gateway.complete([{"role": "user", "content": "Define recursion"}], optimization_context={"user_key": "alice"}))
    second_provider = MockProvider()
    second_gateway = ModelGateway(second_provider, settings=Settings(), catalog=get_model_catalog())
    second_gateway.optimization_service = service
    response = asyncio.run(second_gateway.complete([{"role": "user", "content": "Define recursion"}], optimization_context={"user_key": "alice"}))
    assert response.content == "Mock response"
    assert not second_provider.calls
    assert service.summary()["response_cache_hits"] == 1


def test_model_gateway_runs_workspace_context_through_optimization_service(tmp_path):
    (tmp_path / "auth.py").write_text("def validate_token(token):\n    return token == 'ok'\n", encoding="utf-8")
    workspace, workspace_id, index = _workspace(tmp_path)
    index.refresh(workspace_id)
    service = OptimizationService(workspace, index, db_path=tmp_path / "optimization.sqlite3")
    provider = MockProvider()
    gateway = ModelGateway(provider, settings=Settings(), catalog=get_model_catalog())
    gateway.optimization_service = service
    asyncio.run(gateway.complete(
        [{"role": "system", "content": "Answer precisely."}, {"role": "user", "content": "Debug token validation."}],
        profile="general", optimization_context={"workspace_id": workspace_id, "task": "Debug token validation", "user_key": "alice"},
    ))
    sent = "\n".join(str(item.get("content", "")) for item in provider.calls[0].messages)
    assert "validate_token" in sent
    assert service.summary()["requests"] == 1
    assert service.summary()["retrieved_chunks"] == 1


def test_anthropic_prompt_caching_can_be_disabled_by_configuration():
    from backend.core.schemas import ProviderRequest
    from backend.providers.anthropic_provider import AnthropicProvider

    system, messages, _ = AnthropicProvider._request_parts(
        ProviderRequest(model_id="claude-sonnet-5-5", messages=[{"role": "user", "content": "x" * 3_000, "_cache_prefix": True}]),
        prompt_caching_enabled=False,
    )
    assert not system
    assert messages[0]["content"] == "x" * 3_000
    assert "cache_control" not in messages[0]


def test_anthropic_token_counter_returns_provider_estimate_without_generation():
    from backend.core.schemas import ProviderRequest
    from backend.providers.anthropic_provider import AnthropicProvider

    async def count_tokens(**kwargs):
        assert kwargs["model"] == "claude-sonnet-5-5"
        return SimpleNamespace(input_tokens=321)

    provider = AnthropicProvider("synthetic-key")
    provider._client = SimpleNamespace(messages=SimpleNamespace(count_tokens=count_tokens))
    result = asyncio.run(provider.count_tokens(ProviderRequest(model_id="claude-sonnet-5-5", messages=[{"role": "user", "content": "large request"}])))
    assert result == 321


def test_optimization_statistics_endpoint_is_internal_and_returns_aggregates(tmp_path):
    from fastapi.testclient import TestClient

    app = create_app(
        settings=Settings(), gateway=ModelGateway(MockProvider()),
        usage_db_path=tmp_path / "usage.sqlite3", optimization_db_path=tmp_path / "optimization.sqlite3",
    )
    with TestClient(app, headers={"X-Development-Token": app.state.session_token}) as client:
        response = client.get("/api/v1/usage/optimization")
    assert response.status_code == 200
    assert "cache_hit_rate" in response.json()
    assert "estimated_cost_usd" in response.json()
