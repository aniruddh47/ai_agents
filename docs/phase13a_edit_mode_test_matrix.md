# Phase 1.3B Edit Mode verification matrix

| # | Scenario | Verification |
|---|---|---|
| 1 | Existing file modification | `tests/integration/test_development_api.py::test_mantis_edit_proposal_requires_approval_and_supports_undo` |
| 2 | New file creation | `test_create_apply_exact_content_and_undo` |
| 3 | Selected range modification | `test_selection_scope_preserves_surrounding_lines` |
| 4 | Selected edit cannot change surrounding lines | `test_selection_scope_rejects_changes_outside_selection` |
| 5 | Multi-file proposal and partial application | `test_mantis_edit_workflow_supports_reject_create_partial_apply_and_undo` |
| 6 | Native diff content provider and `vscode.diff` | `vscode-extension/tests/extension-contract.test.mjs` Edit Mode contract test |
| 7 | Pending proposal leaves workspace unchanged | `test_edit_pending_proposal_does_not_mutate_workspace` |
| 8 | Individual file acceptance | `test_mantis_edit_workflow_supports_reject_create_partial_apply_and_undo` |
| 9 | Individual file rejection | `test_reject_leaves_file_unchanged` |
| 10 | Accept all selected changes | `test_mantis_edit_proposal_requires_approval_and_supports_undo` (empty path list selects all) |
| 11 | Reject all pending changes | `test_cancel_pending_proposal_is_non_mutating` |
| 12 | Undo existing file modification | `test_mantis_edit_proposal_requires_approval_and_supports_undo` |
| 13 | Undo a newly created file | `test_create_apply_exact_content_and_undo` |
| 14 | Multi-file checkpoint undo | `test_mantis_edit_workflow_supports_reject_create_partial_apply_and_undo` |
| 15 | Unsaved editor buffer conflict | `test_unsaved_editor_path_blocks_approval` |
| 16 | External file change conflict | `test_stale_disk_content_is_preserved` |
| 17 | Stale selection snapshot | `test_selected_scope_requires_a_current_document_snapshot` |
| 18 | Duplicate approval replay | `test_duplicate_approval_is_rejected` |
| 19 | Invalid proposal ID | `test_approval_rejects_wrong_proposal_id` |
| 20 | Workspace binding / isolation | `test_approval_rejects_wrong_workspace_binding` and `test_foreign_workspace_cannot_apply_valid_proposal` |
| 21 | Path traversal | `test_traversal_proposal_is_invalid_and_not_applied` |
| 22 | Sensitive file protection | `test_sensitive_path_proposal_is_invalid_and_not_applied` |
| 23 | Unicode and Windows CRLF round trip | `test_crlf_and_unicode_survive_apply_and_undo_byte_exactly` |
| 24 | Ask and Plan stay read-only | `tests/integration/test_development_api.py::test_edit_mode_does_not_turn_chat_into_a_file_change` |
| 25 | Approval and undo make no model calls | `test_apply_and_undo_do_not_make_additional_model_calls` |
| 26 | Proposal request replay | `test_edit_request_id_cannot_be_replayed_to_replace_proposal` |
| 27 | Cancellation before approval | `test_cancel_pending_proposal_is_non_mutating` |
| 28 | Undo refuses later user changes | `test_undo_does_not_overwrite_subsequent_user_edit` |
| 29 | New-file collision preserves user file | `test_create_conflict_is_reported_without_overwrite` |
| 30 | Untrusted workspace gate | `test_untrusted_workspace_cannot_propose_edits` |
| 31 | Conversation binding | `test_proposal_metadata_binds_request_and_conversation` |
| 32 | Pending proposal survives backend restart | `test_pending_proposal_recovers_after_backend_restart_and_applies` |
| 33 | Persistent source payload is not stored as plaintext | `test_persisted_proposal_database_does_not_contain_plain_source` |
| 34 | Stored proposal tampering is rejected | `test_proposal_protected_payload_detects_tampering` |
| 35 | Proposal is hidden from a different conversation | `test_restored_proposal_is_not_returned_for_other_conversation` |
| 36 | Expired pending proposal cannot be approved | `test_pending_proposal_expiry_prevents_approval` |
| 37 | Mixed existing and newly created files | `test_mixed_multi_file_approval_rejects_remaining_and_undoes_applied` |
| 38 | Partial approval followed by rejection of remaining files | `test_mixed_multi_file_approval_rejects_remaining_and_undoes_applied` |
| 39 | Partial batch undo restores only applied paths | `test_mixed_multi_file_approval_rejects_remaining_and_undoes_applied` |
| 40 | Validate every batch target before first write | `test_batch_validates_all_files_before_any_mutation` |
| 41 | Failure during second file operation rolls back first | `test_failure_on_second_file_rolls_back_first` |
| 42 | Concurrent user modification blocks rollback overwrite | `test_rollback_preserves_concurrent_user_change_and_reports_recovery` |
| 43 | Rollback failure is reported as incomplete | `test_rollback_preserves_concurrent_user_change_and_reports_recovery` |
| 44 | Checkpoint undo survives service restart | `test_checkpoint_undo_after_service_restart` |
| 45 | Workspace trust is required after restart | `test_reopen_untrusted_workspace_cannot_list_pending_changes` |
| 46 | Deleted target before approval is rejected | `test_file_deleted_before_approval_is_rejected` |
| 47 | Rejected change cannot later be applied | `test_rejected_change_cannot_be_applied_later` |
| 48 | Applied proposal state and undo recover after restart | `test_restored_status_and_undo_are_available_without_provider_calls` |
| 49 | Approval after recovery makes no provider calls | `test_pending_proposal_recovers_after_backend_restart_and_applies` |
| 50 | Restored undo makes no provider calls | `test_restored_status_and_undo_are_available_without_provider_calls` |
| 51 | Proposal payload encryption round trip | `test_persisted_proposal_database_does_not_contain_plain_source` |
| 52 | Existing CRLF document is restored byte-exactly | `test_crlf_and_unicode_survive_apply_and_undo_byte_exactly` |
| 53 | New file content mismatch blocks undo deletion | `test_undo_does_not_overwrite_subsequent_user_edit` (modified file path); `test_create_undo_preserves_later_user_content` |
| 54 | Multiple new files are rolled back on failure | `test_failure_on_second_file_rolls_back_first` |
| 55 | Rejected files remain unchanged in mixed proposal | `test_mixed_multi_file_approval_rejects_remaining_and_undoes_applied` |
| 56 | Individual file application leaves other paths pending | `test_mixed_multi_file_approval_rejects_remaining_and_undoes_applied` |
| 57 | Proposal workspace binding survives new process identity | `test_pending_proposal_recovers_after_backend_restart_and_applies` |
| 58 | Persisted proposal cannot be attached to another conversation | `test_restored_proposal_is_not_returned_for_other_conversation` |
| 59 | Invalid proposal content is not applied | `test_sensitive_path_proposal_is_invalid_and_not_applied` |
| 60 | Untrusted workspace cannot access proposal recovery | `test_reopen_untrusted_workspace_cannot_list_pending_changes` |
| 61 | Undo of a newly created file preserves later user content | `test_create_undo_preserves_later_user_content` |
| 62 | Accept remaining files after an earlier partial approval | `test_accept_remaining_changes_after_individual_review` |
| 63 | Reject remaining files after partial approval reports partial | `test_reject_remaining_changes_keeps_applied_file_and_reports_partial` |
| 64 | Explicit Reject All resolves every pending file | `test_explicit_reject_all_marks_every_file_rejected` |
| 65 | Persistent task ID cannot be rebound to another workspace | `test_duplicate_proposal_id_cannot_be_bound_to_another_workspace` |
| 66 | Restored proposal with changed target becomes stale on approval | `test_proposal_restored_after_file_changed_becomes_conflict` |
| 67 | Interrupted second-file apply is reconciled before retry | `test_crash_during_second_create_is_reconciled_without_reapplying` |
| 68 | Interrupted undo is reconciled to original content | `test_crash_during_undo_is_reconciled_to_original_state` |
| 69 | Normalized traversal path is rejected | `test_normalized_traversal_proposal_path_is_not_applied` |
| 70 | HTML/CSS/JavaScript files apply together as one proposal | `test_multiple_new_files_can_be_approved_as_one_atomic_proposal` |
| 71 | Switching workspace cannot disclose another root's proposal | `test_workspace_switch_does_not_restore_another_roots_proposals` |
| 72 | Rejected status persists and cannot be replayed after restart | `test_rejected_status_persists_across_backend_restart` |
| 73 | Completed proposal diff uses saved original checkpoint content | `test_review_preview_reuses_original_checkpoint_after_apply` |
| 74 | All nine offline fixtures use real proposal, approval, checkpoint and undo services | `test_each_mock_fixture_uses_proposal_approval_checkpoint_and_undo` (9 parametrized executions) |
| 75 | Undoing partial acceptance permits fresh approval of remaining changes and a second safe undo | `test_partial_undo_keeps_remaining_pending_changes_approvable_and_undoable` |
| 76 | HTML/CSS/JavaScript dependent partial approval requires prerequisites and then permits the remaining file | `test_html_css_javascript_partial_approval_respects_declared_dependencies` |
| 77 | A declared dependency omitted from a proposal invalidates the dependent file | `test_missing_declared_dependency_invalidates_proposal` |
| 78 | Proposal status is shown once, with the card as the only proposal heading | extension contract: proposal cards have one heading |
| 79 | Change counts render middle-dot separators and Unicode minus signs | extension contract: proposal cards have one heading |
| 80 | Dependency and applied status are separate blocks with actionable prerequisite guidance | `test_html_css_javascript_partial_approval_respects_declared_dependencies`; extension contract |
| 81 | Pending Mantis diff tabs close after decisions, while historical and unrelated diffs remain open | extension contract: pending Mantis diffs close on decision |
| 82 | Conversation stays independently scrollable and the composer remains visible at 280-700 px | extension contract: sidebar layout |
| 83 | Offline mode has a visible accessible simulation badge | extension contract: offline simulation remains visibly labeled |
| 84 | Proposal state remains scoped after restart and failed undo refreshes the conflict card | existing persistence and undo recovery integration tests |

All backend workflow cases use isolated pytest temporary workspaces and authenticated local API clients. The extension source contract test verifies the command, authenticated client, approval-bound proposal ID, native virtual-document diff provider, and review controls. A visual GUI review is tracked separately from these programmatic checks.
