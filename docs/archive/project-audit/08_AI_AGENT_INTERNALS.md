# AI Agent Internal Architecture

## Agent families

`backend/core/base_agent.py` defines the reusable Phase 1 agent contract. `backend/agents/sample_agent` is an offline-testable example. `backend/agents/development` is Mantis A06 and is the relevant migration source. The other configured agent packages are scaffolds/README-only and are not connected production modes.

## Mantis request flow

```text
UnifiedAssistantPanel / api.ts
  -> POST /api/v1/development/chat, /edit/propose or /agent/start
  -> development.py validates token, workspace and request schema
  -> DevelopmentAgent / AgentService selects bounded mode
  -> ContextService + WorkspaceService collect allowed context
  -> IntentRouter classifies request (rules first, optional structured LLM fallback)
  -> ModelGateway selects approved profile and calls GroqProvider/LiteLLM
  -> structured response is validated with Pydantic schemas
  -> EditService/AgentService creates proposal/checkpoint or read-only answer
  -> REST/SSE response and local conversation/run persistence
```

## LangGraph evidence

The repository uses bounded `StateGraph` workflows in the development path for chat/plan/edit/agent orchestration. `backend/workflows/__init__.py` is only a future-work marker, so there is no single central workflow registry. LangGraph is used as a bounded state machine around validation/model/proposal stages; it is not evidence of unlimited autonomous execution.

## State and transitions

Agent task state includes task/workspace/conversation IDs, mode/status, progress, plan/checklist, proposed changes, model usage, question/options, command state, errors and acceptance records. Durable `RunStore` maps UI task states such as `pending_approval` to durable `waiting_for_approval`. Worker events include queued, started, tool results, progress, approval boundaries, heartbeat and failure/completion events.

```mermaid
stateDiagram-v2
  [*] --> queued
  queued --> running
  running --> waiting_for_provider
  waiting_for_provider --> running
  running --> waiting_for_user
  running --> waiting_for_approval
  waiting_for_user --> running
  waiting_for_approval --> running
  running --> completed
  running --> failed
  running --> paused
  paused --> running
  running --> cancelled
  waiting_for_approval --> completed: apply/reject
```

## Tool loop

Agent repository tools in `backend/tools/repository.py` expose list, read, search, repository inspection and dependency discovery. The worker additionally journals actions such as file reads/search/edit and can stage proposals. The evidence supports a bounded inspection/proposal/approval loop, not a fully autonomous run-test-fix loop: approved test execution, corrective loops, dynamic tool policy and final verification remain gaps.

## Provider and response processing

`ModelGateway` owns profile lookup, approved-model enforcement, retries/fallback policy, JSON parsing, usage normalization and latency. `GroqProvider` delegates to LiteLLM and converts errors through `backend/providers/errors.py`. Mantis A06 intentionally uses GPT-OSS 20B with fallback disabled in the documented edit/agent path, so a Groq rate limit can fail the task instead of silently switching models.

## Key architectural risk

The run database contains both a durable row status and serialized task state. `RunStore.save_state` is authoritative when used, while `set_status` updates row columns separately. Worker failure/recovery paths must update both consistently; otherwise a dead worker can appear as `running` in the UI. This is directly relevant to the VS Code extension's progress and cancellation UX.
