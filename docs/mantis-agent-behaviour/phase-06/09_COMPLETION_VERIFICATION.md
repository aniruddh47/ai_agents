# Completion and Verification

Agent responses now expose separate execution, change, and verification fields. Applied changes remain `verification_status=pending` until an actual allowlisted verification command is run through the new verification endpoint.

Evidence records command, exit code, bounded stdout/stderr, duration, and timestamp. Failed checks produce `failed`; successful checks produce `verified`. Later changes or undo move the verification state to `stale`/`pending`. Delayed worker results cannot overwrite a cancelled durable state.
