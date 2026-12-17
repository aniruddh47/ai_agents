# Agent Modes Analysis

| Mode | Evidence | Classification | File mutation | Approval/cancel | Main gap |
|---|---|---|---|---|---|
| Ask | `DevelopmentChatRequest.mode`, `chat()` and assistant UI | IMPLEMENTED AND CONNECTED | No | Request is bounded; no streaming stop | Add streaming/cancellation and richer context |
| Plan | `mode="plan"`, plan/checklist schema and bounded graph | IMPLEMENTED AND CONNECTED | No | Plan/user boundary exists | Structured plan persistence/progress needs strengthening |
| Edit | `EditService`, `/edit/propose`, apply/reject/undo, Monaco diff | IMPLEMENTED AND CONNECTED | Yes, only after approval | Strong approval/hash/checkpoint path | Durable edit checkpoints and full desktop click-through verification |
| Agent | `AgentService`, `agent_loop.py`, worker/supervisor, repository tools | PARTIALLY IMPLEMENTED | Proposal then approval | Pause/resume/cancel endpoints and approval | Complete autonomous loop, test/repair, robust failure state reconciliation |
| Debug | No distinct backend mode/schema/graph found | NOT IMPLEMENTED | No | No | Use diagnostics/terminal/debugger adapter and workflow |
| Review | Frontend review utilities exist; no dedicated backend review agent | UI ONLY / PARTIALLY IMPLEMENTED | No | No dedicated review approval | Connect repository/Git diff context to a review graph |
| Test generation | Run/test utilities exist, but no dedicated generation mode | PARTIALLY IMPLEMENTED | Could propose edits | No separate mode | Add test-plan/generation/verification workflow |
| Code review security | Package scaffold/README only | NOT IMPLEMENTED | No | No | Implement and register agent |

## Agent mode evidence boundary

The existence of a UI button or route is not treated as proof of an autonomous feature. Working classifications above require a connected route/service and tests or documented implementation evidence. Historical reports describe prior verification; they are not current runtime verification for this read-only audit.

## Shared safeguards

System prompts instruct the assistant to read before writing, avoid secrets, treat repository text as untrusted, prefer approval and never claim unverified work. Workspace service/path policy and Pydantic limits apply before file operations. The terminal WebSocket is user-facing and intentionally separate from AI command execution.
