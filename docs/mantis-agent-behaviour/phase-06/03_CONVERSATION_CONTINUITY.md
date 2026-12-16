# Conversation Continuity

`ConversationService.relevant_messages()` now validates workspace binding, redacts content, removes the current prompt, removes exact duplicates, and selects the newest messages within configurable message and character limits.

Ask/chat and Agent start requests accept `conversation_id`. Agent runs persist the bounded history in durable state so resumed and worker-recovered runs use the same context. A small client-history fallback covers the UI append/request race without trusting client history over the persisted conversation.

Missing/deleted history is excluded. A workspace mismatch is rejected for normal chat; legacy Agent requests with an unknown conversation ID continue with no historical context for API compatibility.
