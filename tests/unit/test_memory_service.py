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
<<<<<<< HEAD
            structured_data={
                "proposals": [{
                    "action": "add",
                    "fact": "Tests are run with pytest -q",
                    "reason": "The project documentation names this command.",
                }]
            },
=======
            structured_data={"proposals": [{
                "action": "add",
                "fact": "Tests are run with pytest -q",
                "reason": "The project documentation names this command.",
            }]},
>>>>>>> a52dd8dc11557d669fe4c7daba0bce812b1a63d8
            usage=TokenUsage(prompt_tokens=10, completion_tokens=10, total_tokens=20),
            latency_ms=1,
        )


<<<<<<< HEAD
def test_memory_proposal_persists_and_approval_updates_file(tmp_path):
=======
def test_memory_proposal_is_pending_until_approval(tmp_path):
>>>>>>> a52dd8dc11557d669fe4c7daba0bce812b1a63d8
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    db_path = tmp_path / "state" / "memory.sqlite3"
    service = MemoryService(workspace, db_path)
<<<<<<< HEAD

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
=======
    proposal = service.propose(workspace_id, MemoryProposalRequest(
        action="add", fact="Tests are run with pytest -q",
        reason="The project documentation names this command.",
    ))

    reloaded = MemoryService(workspace, db_path)
    assert reloaded.list_proposals(workspace_id)[0].proposal_id == proposal.proposal_id
    assert not (tmp_path / ".mantis" / "memory.md").exists()
>>>>>>> a52dd8dc11557d669fe4c7daba0bce812b1a63d8

    approved = reloaded.approve(workspace_id, proposal.proposal_id)
    assert approved.status == "approved"
    assert "- Tests are run with pytest -q" in (tmp_path / ".mantis" / "memory.md").read_text(encoding="utf-8")
    assert reloaded.list_proposals(workspace_id) == []


<<<<<<< HEAD
=======
def test_memory_rejection_duplicate_secret_and_missing_update_are_blocked(tmp_path):
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    service = MemoryService(workspace, tmp_path / "memory.sqlite3")
    service.propose(workspace_id, MemoryProposalRequest(action="add", fact="Use PascalCase", reason="Observed."))

    for request, code in [
        (MemoryProposalRequest(action="add", fact="Use PascalCase", reason="Duplicate."), "memory_duplicate"),
        (MemoryProposalRequest(action="add", fact="API key = gsk_123456789012345", reason="Secret."), "memory_sensitive_data"),
        (MemoryProposalRequest(action="update", fact="Use npm test", existing_fact="Missing", reason="Changed."), "memory_fact_not_found"),
    ]:
        try:
            service.propose(workspace_id, request)
        except MemoryError as exc:
            assert exc.code == code
        else:
            raise AssertionError(f"Expected {code}")


>>>>>>> a52dd8dc11557d669fe4c7daba0bce812b1a63d8
def test_memory_rejection_does_not_modify_file(tmp_path):
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    service = MemoryService(workspace, tmp_path / "memory.sqlite3")
<<<<<<< HEAD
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
=======
    proposal = service.propose(workspace_id, MemoryProposalRequest(action="add", fact="Use PascalCase", reason="Observed."))

    assert service.reject(workspace_id, proposal.proposal_id).status == "rejected"
    assert not (tmp_path / ".mantis" / "memory.md").exists()


def test_memory_extracts_pending_proposals_through_provider_independent_gateway(tmp_path):
>>>>>>> a52dd8dc11557d669fe4c7daba0bce812b1a63d8
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    service = MemoryService(workspace, tmp_path / "memory.sqlite3")

<<<<<<< HEAD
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
=======
    proposals, error = asyncio.run(service.extract(
        MemoryGateway(), workspace_id, task="Remember the test command.",
        answer="The test command is pytest -q.", context="README: Run pytest -q.",
        profile="reasoning",
    ))

    assert error is None
    assert len(proposals) == 1
    assert proposals[0].status == "pending"
    assert not (tmp_path / ".mantis" / "memory.md").exists()
>>>>>>> a52dd8dc11557d669fe4c7daba0bce812b1a63d8
