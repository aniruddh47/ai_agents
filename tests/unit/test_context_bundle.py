from __future__ import annotations

import pytest

from backend.services.context_bundle import (
    ContextBundleBuilder,
    ContextBundleError,
    ContextItemInput,
    RequiredContextTooLarge,
)


def test_context_bundle_records_six_context_dimensions_and_redacts_content():
    bundle = (
        ContextBundleBuilder(
            request_id="ask-1",
            mode="ask",
            workspace_id="workspace-1",
            canonical_workspace_path="c:/repo",
            scope_validated=True,
            conversation_id="conversation-1",
            hard_input_limit=2_000,
        )
        .add(ContextItemInput(
            source="conversation",
            content="Previous answer",
            conversation_id="conversation-1",
            source_reference="conversation message 2",
            retrieval_method="persisted_history",
            authorized=True,
        ))
        .add(ContextItemInput(
            source="memory",
            content="The API uses token=gsk_sensitive_value",
            memory_id="memory-1",
            source_reference="approved memory entry",
            retrieval_method="relevant_entries",
            authorized=True,
        ))
        .add(ContextItemInput(
            source="active_file",
            path="src/app.py",
            content="print('ok')",
            source_reference="editor active document",
            retrieval_method="editor_buffer",
            authorized=True,
        ))
        .build("Explain token=gsk_request_secret in this code", selection="print('ok')")
    )

    assert bundle.items[0].source == "user_request"
    assert bundle.items[1].source == "selection"
    assert bundle.items[2].conversation_id == "conversation-1"
    assert bundle.memory_ids == ["memory-1"]
    assert bundle.items[4].path == "src/app.py"
    assert bundle.token_budget.allocated_input_tokens <= bundle.token_budget.hard_input_limit
    assert "gsk_sensitive_value" not in bundle.model_dump_json()
    assert "gsk_request_secret" not in bundle.user_request
    assert bundle.items[4].provenance.redacted is False
    assert bundle.items[3].provenance.redacted is True


def test_user_request_and_selection_over_hard_limit_fail_without_truncation():
    builder = ContextBundleBuilder(request_id="ask-overflow", mode="ask", hard_input_limit=10)

    with pytest.raises(RequiredContextTooLarge, match="Required context exceeds the hard input limit") as error:
        builder.build("word " * 30, selection="selected " * 30)

    assert error.value.code == "required_context_exceeds_hard_limit"
    assert "shorten the request or selection" in str(error.value)


def test_optional_items_are_excluded_explicitly_when_budget_is_full():
    bundle = (
        ContextBundleBuilder(
            request_id="plan-1",
            mode="plan",
            workspace_id="workspace-1",
            scope_validated=True,
            hard_input_limit=80,
            preferred_input_limit=80,
        )
        .add(ContextItemInput(source="explicit_file", path="src/a.py", content="a " * 200, authorized=True))
        .build("Plan the change", selection="Keep this selection")
    )

    excluded = next(item for item in bundle.items if item.source == "explicit_file")
    assert excluded.included is False
    assert excluded.exclusion_reason == "preferred_input_budget"
    assert excluded.truncated is False
    assert all(item.included for item in bundle.items if item.required)


def test_path_and_conversation_scope_are_rejected_before_mode_wiring():
    with pytest.raises(ContextBundleError, match="validated workspace scope"):
        ContextBundleBuilder(request_id="edit-1", mode="edit", workspace_id="workspace-1").add(
            ContextItemInput(source="active_file", path="src/app.py", content="x")
        ).build("Edit this")

    with pytest.raises(ContextBundleError, match="does not match"):
        ContextBundleBuilder(
            request_id="ask-2", mode="ask", conversation_id="conversation-1"
        ).add(ContextItemInput(source="conversation", content="x", conversation_id="conversation-2")).build("Explain")


def test_rendered_bundle_contains_each_included_item_once_and_no_excluded_item():
    bundle = (
        ContextBundleBuilder(
            request_id="ask-render",
            mode="ask",
            system_prompt="SYSTEM",
            hard_input_limit=90,
            preferred_input_limit=90,
        )
        .add(ContextItemInput(source="conversation", content="history-marker", role="user", authorized=True))
        .add(ContextItemInput(source="memory", content="memory-marker " * 200, memory_id="m1", authorized=True))
        .build("request-marker", selection="selection-marker")
    )
    rendered = bundle.render_messages("SYSTEM")
    encoded = "\n".join(item["content"] for item in rendered)
    included = [item for item in bundle.items if item.included]
    excluded = [item for item in bundle.items if not item.included]
    assert sum("history-marker" in item["content"] for item in rendered) == 1
    assert all(item.content in encoded for item in included)
    assert all(item.content not in encoded for item in excluded)
    assert all(item.truncated is False for item in bundle.items)
    assert bundle.token_budget.allocated_input_tokens <= bundle.token_budget.hard_input_limit
