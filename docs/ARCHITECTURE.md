# Phase 1 Architecture

The backend is organized around one stable execution boundary:

```text
FastAPI -> AgentRegistry -> BaseAgent -> ModelGateway -> BaseProvider -> Groq/LiteLLM
                                              \-> MockProvider (offline tests)
```

`ModelGateway` owns profile selection, the approved-model allowlist, retries, safe fallback, JSON parsing, token telemetry, and latency measurement. Agents do not import LiteLLM or call external APIs.

The four configured profiles are `general` and `coding` on Qwen3.8 27B, plus `reasoning` and `planning` on GPT-OSS 20B. YAML is the source of truth for model and agent metadata. LangGraph is included as a future workflow dependency; Phase 1 workflows remain intentionally minimal.

## Phase 1 boundaries

The sample agent is implemented. The 11 production agent packages are scaffolds. There is no frontend, production database, RAG pipeline, n8n workflow, local model download, or paid-provider integration.

