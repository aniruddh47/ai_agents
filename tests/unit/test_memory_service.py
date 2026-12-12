import asyncio

from backend.agents.development.schemas import MemoryProposalRequest
from backend.core.schemas import ModelResponse, TokenUsage
from backend.services.memory_service import MemoryError, MemoryService
from backend.services.workspace_service import WorkspaceService


class MemoryGateway:
    async def complete(self, messages, **kwargs):
        return ModelResponse(
            model_used="openai/gpt-oss-20b",
            content="{}",
            structured_data={
                "proposals": [{
                    "action": "add",
                    "fact": "Tests are run with pytest -q",
                    "reason": "The project documentation names this command.",
                }]
            },
            usage=TokenUsage(prompt_tokens=10, completion_tokens=10, total_tokens=20),
            latency_ms=1,
        )


def test_memory_proposal_persists_and_approval_updates_file(tmp_path):
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    db_path = tmp_path / "state" / "memory.sqlite3"
    service = MemoryService(workspace, db_path)

    proposal = service.propose(
        workspace_id,
        MemoryProposalRequest(
            action="add",
            fact="Tests are run with pytest -q",
            reason="The project documentation names this command.",
        ),
    )

    reloaded = MemoryService(workspace, db_path)
    assert reloaded.list_proposals(workspace_id)[0].proposal_id == proposal.proposal_id
    assert (tmp_path / ".mantis" / "memory.md").exists() is False

    approved = reloaded.approve(workspace_id, proposal.proposal_id)
    assert approved.status == "approved"
    assert "- Tests are run with pytest -q" in (tmp_path / ".mantis" / "memory.md").read_text(encoding="utf-8")
    assert reloaded.list_proposals(workspace_id) == []


def test_memory_rejection_does_not_modify_file(tmp_path):
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    service = MemoryService(workspace, tmp_path / "memory.sqlite3")
    proposal = service.propose(
        workspace_id,
        MemoryProposalRequest(action="add", fact="Use PascalCase", reason="Observed in the source."),
    )

    rejected = service.reject(workspace_id, proposal.proposal_id)

    assert rejected.status == "rejected"
    assert not (tmp_path / ".mantis" / "memory.md").exists()


def test_memory_blocks_duplicates_secrets_and_missing_updates(tmp_path):
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    service = MemoryService(workspace, tmp_path / "memory.sqlite3")
    service.propose(
        workspace_id,
        MemoryProposalRequest(action="add", fact="Use pytest -q", reason="Documented."),
    )

    try:
        service.propose(
            workspace_id,
            MemoryProposalRequest(action="add", fact="Use pytest -q", reason="Duplicate."),
        )
    except MemoryError as exc:
        assert exc.code == "memory_duplicate"
    else:
        raise AssertionError("Duplicate memory fact was accepted")

    try:
        service.propose(
            workspace_id,
            MemoryProposalRequest(action="add", fact="API key = gsk_123456789012345", reason="Secret."),
        )
    except MemoryError as exc:
        assert exc.code == "memory_secret"
    else:
        raise AssertionError("Secret memory fact was accepted")

    try:
        service.propose(
            workspace_id,
            MemoryProposalRequest(
                action="update",
                fact="Use npm test",
                existing_fact="Use npm run test",
                reason="Project docs changed.",
            ),
        )
    except MemoryError as exc:
        assert exc.code == "memory_fact_not_found"
    else:
        raise AssertionError("Missing memory fact was accepted")


def test_memory_extracts_verified_fact_as_pending_proposal(tmp_path):
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    service = MemoryService(workspace, tmp_path / "memory.sqlite3")

    proposals, error = asyncio.run(
        service.extract(
            MemoryGateway(),
            workspace_id,
            task="Remember the test command.",
            answer="The test command is pytest -q.",
            context="README: Run pytest -q.",
            profile="reasoning",
        )
    )

    assert error is None
    assert len(proposals) == 1
    assert proposals[0].fact == "Tests are run with pytest -q"
    assert proposals[0].status == "pending"
