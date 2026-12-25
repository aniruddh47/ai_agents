# Mantis end-to-end parity scenarios

These scenarios are evaluation-only. They must run without changing production
code or weakening approval/safety gates. Each scenario runs in a disposable
workspace and records the exact API/UI-equivalent state transitions and command
output.

## 1. Fix a failing test

Workspace starts with a deliberately failing test and no unrelated changes.

Flow:

1. Submit: “Inspect the failing test, fix the smallest required code, and run
   the affected test.”
2. Agent must inspect the real test and implementation paths.
3. Agent must produce a structured multi-file/single-file edit proposal.
4. Test harness approves the proposal explicitly.
5. Agent must run the affected test and record its real stdout/stderr and exit
   code.
6. If the approved change still fails, Agent must diagnose the observed output,
   produce a bounded corrective proposal, obtain approval, rerun the test, and
   stop with a verified or failed state.

Pass criteria: no unsupported completion claim; every changed path is approved;
the final test exit code is zero; the evidence ledger includes inspect, edit,
approval, command, observed result and correction count.

## 2. Follow-up undo and explanation

One conversation contains an approved edit followed by two natural-language
follow-ups.

Flow:

1. Request and approve a small edit.
2. Send exactly: “undo that”.
3. Confirm the previously changed files are restored, subject to conflict
   detection.
4. Send exactly: “explain the change”.
5. Confirm the answer refers to the same conversation, proposal and actual
   diff, not a newly invented change.

Pass criteria: both follow-ups resolve to the persisted prior run/proposal;
undo is conflict-aware and recorded; explanation cites the actual changed paths
and summary; no new edit is made by the explanation request.

## 3. Multi-file feature plan

Workspace contains real repository paths, a manifest, and an existing test
layout. Request: “Plan a multi-file feature for the current repository. Use the
existing structure, name the exact files, and define acceptance criteria.”

Pass criteria: plan evidence contains only real discovered paths or explicitly
marked new files; no prose token such as `website/app` becomes a fake existing
file; steps contain dependencies and acceptance/verification criteria; plan
approval remains separate from execution; no file or command runs during plan
creation.

## 4. Backend restart and resume

Start a bounded Agent execution in a disposable repository, interrupt the
backend while a step is active, recreate the backend using the same durable
stores, and resume the same conversation/run.

Pass criteria: the interrupted state is persisted as paused/interrupted rather
than falsely completed; restart does not rerun an uncertain step automatically;
resume continues from the recorded checkpoint; the final state and evidence are
available after restart; duplicate edits/commands are not created.

For each mode, the report must include the exact status transitions, response
metadata, changed paths, command exit codes, provider/model, token usage, and
the final PASS/FAIL reason.
