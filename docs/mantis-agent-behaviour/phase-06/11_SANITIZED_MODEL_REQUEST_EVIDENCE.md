# Sanitized Model Request Evidence

The deterministic Phase 0.6 integration test captured provider request objects from `MockProvider` only. Evidence is sanitized and contains no credentials or private production records.

Conversation evidence: a persisted prior user message and assistant decision appeared in the next request; the current prompt appeared exactly once.

Memory evidence: a relevant React/Expo fact appeared in assembled context for a React settings query, while an unrelated PostgreSQL fact did not.

Tool evidence: `search_symbols` returned a current Python method with its `Worker` container and bounded structured fields. Verification evidence recorded a real local `python verify.py` exit code of 0.
