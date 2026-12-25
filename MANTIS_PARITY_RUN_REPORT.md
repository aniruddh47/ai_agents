# Mantis parity scenario run report

Run date: 2026-12-23

The parity definitions are in [tests/evals/parity_scenarios.md](tests/evals/parity_scenarios.md) and the disposable runner is [scripts/run_parity_scenarios.py](scripts/run_parity_scenarios.py).

## Provider/evaluation fixes verified

- Groq Qwen requests now clamp `max_tokens` to `16384` at the provider boundary.
- Anthropic HTTP 400 bodies are logged in full after secret redaction and are included in the normalized provider cause.
- Live eval mode disables the application MockProvider safety fallback through an evaluation-only environment flag.
- Offline S1 uses scripted AgentLoop `edit_file`/`finish` tool calls because the generic MockProvider does not invent real tool calls. Offline S2's existing deterministic edit fixture does produce a real file edit.

Backend regression suite: `508 passed, 626 warnings`.

## Offline / MockProvider

Command:

~~~text
python scripts/run_parity_scenarios.py --mode offline
~~~

Result: **3/4 passed**

### S1 — fix failing test — PASS

~~~text
S1_VERIFY_EVIDENCE: command=python -m pytest -q -p no:asyncio; exit_code=0
stdout: . [100%] 1 passed in 0.03s
SCENARIO_RESULT: PASS; final_status=applied; verification=verified
~~~

The scripted offline response staged `calculator.py`, approval applied it, and
the verification command passed.

### S2 — undo and explain — PASS

~~~text
OFFLINE_MOCK_EDIT: real_edit=True; applied_status=200
SCENARIO_RESULT: PASS; restored=True; explanation_chars=61; actual_explanation=True
~~~

The deterministic MockProvider fixture created `example.py`; the same
conversation/task checkpoint was undone and the explanation named the actual
file and function.

### S3 — multi-file plan — PASS

~~~text
SCENARIO_RESULT: PASS; real_paths=True; new_path=True;
acceptance_evidence=True; status=AWAITING_APPROVAL
~~~

The plan included `src/app.py`, `tests/test_app.py`, proposed `src/parking.py`,
acceptance evidence, and retained the approval boundary without changing files.

### S4 — restart and resume — FAIL

~~~text
GET /api/v1/development/executions/<id> -> 403
{"code":"execution_scope_mismatch"}
SCENARIO_RESULT: FAIL; restart_status=None; resumed=False
~~~

The restarted backend registered a different workspace identity, so the
persisted execution could not be resumed through the original scope.

## Live provider

Command:

~~~text
python scripts/run_parity_scenarios.py --mode live --summary-only
~~~

Result: **1/4 passed**. This is a real-provider result; MockProvider fallback
was disabled for this run.

Anthropic's full sanitized 400 body reported the cause:

~~~text
You have reached your specified workspace API usage limits.
You will regain access on 2027-01-01 at 00:00 UTC.
~~~

Groq no longer returned the previous `max_tokens must be <= 16384` error. The
remaining live failures included provider rate limiting and, in one attempt, a
malformed tool-call response.

### Final live results

~~~text
S1: SCENARIO_RESULT: FAIL; final_status=poll_timeout; verification=pending
S2: SCENARIO_RESULT: FAIL; exception=ProviderError: all_approved_models_unavailable
S3: SCENARIO_RESULT: PASS; real_paths=True; new_path=True; acceptance_evidence=True; status=AWAITING_APPROVAL
S4: SCENARIO_RESULT: FAIL; restart_status=None; resumed=False
SUMMARY 1/4 passed
~~~

The live failures are genuine provider/restart failures, not silent MockProvider
successes.
