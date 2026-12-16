# Error Recovery

Existing approval, undo, action-journal, cancellation, provider waiting, and worker recovery paths were preserved. Repeated tool failures remain bounded by the existing budget. Index refresh is treated as derived-cache failure and does not terminate an Agent run.

Malformed symbol arguments, invalid kinds, sensitive paths, deleted files, missing conversations, and workspace mismatch are handled with bounded errors or safe empty history. No unrestricted terminal execution was introduced.
