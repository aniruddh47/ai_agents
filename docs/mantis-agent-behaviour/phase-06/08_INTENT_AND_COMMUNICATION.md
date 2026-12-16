# Intent and Communication

The deterministic router now recognizes common Hindi/Hinglish explanation requests, status requests, cancellation, undo, follow-up instructions, UI-only scope, and backend-only scope before any model classification.

Explicit controls remain separate metadata (`control` and `scope`) and do not grant permissions. Existing Ask/Plan/Edit/Agent routing and approval boundaries remain unchanged. The shared prompt continues to require evidence before claiming edits, command execution, or test success.
