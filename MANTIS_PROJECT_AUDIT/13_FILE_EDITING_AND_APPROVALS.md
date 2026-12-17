# File Editing and Approval System

## Existing transaction

1. User submits an Edit or Agent request with workspace/task/current-file/selection/context.
2. API validates schema, workspace identity and path policy.
3. Context and model workflow read allowed files and request structured proposed changes.
4. EditService validates change type, path, size, content and original hash; it computes additions/deletions and creates a ChangeSet.
5. Renderer displays a Monaco diff and per-file/all accept/reject controls.
6. Apply endpoint checks selected paths, unsaved paths and current hashes before writing.
7. CheckpointService records originals/applied hashes; partial failure attempts rollback.
8. Undo restores only when current content still matches the known applied version; unrelated edits produce conflict.

## Safety features found

Approval boundary, path validation, sensitive-file protection, source hashes, dirty/unsaved path refusal, duplicate/path validation, structured status values, checkpoint metadata and conflict-aware undo are present. The agent prompt also forbids claiming edits without tool evidence.

## Limitations

Binary handling is refusal/preview-oriented rather than a rich binary patch model. Native unsaved editor buffers are represented in API payloads but the browser and backend cannot fully replace VS Code's document model. Durable checkpoint scope differs across edit and agent flows. A worker/provider failure after staging must be reconciled so the UI does not misreport a pending or active task.

## VS Code mapping

Use TextDocument version/hash as the precondition, WorkspaceEdit for atomic multi-file text edits, vscode.diff for preview, and native QuickPick/Buttons for approval. Keep backend ChangeSet as the proposal/audit record. If the user changes a document between proposal and apply, refresh/reject rather than overwriting the buffer.

