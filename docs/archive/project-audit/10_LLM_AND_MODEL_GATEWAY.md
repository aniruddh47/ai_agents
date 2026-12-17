# LLM and Model Gateway

## Configuration

`configs/models.yaml` approves `qwen/qwen3.8-27b` and `openai/gpt-oss-20b`. General/coding profiles use Qwen; reasoning/planning use GPT-OSS 20B. `configs/providers.yaml` declares Groq at `https://api.groq.com/openai/v1`, with `GROQ_API_KEY` named as the secret source. `openai_compatible` is configuration-only and not approved for repository code.

## Call path

```text
agent/router -> ModelGateway.complete(...) -> selected BaseProvider
  -> GroqProvider -> LiteLLM completion/async completion
  -> normalized response (content, structured data, usage, latency)
```

`ModelGateway` prevents unapproved model IDs, applies profile policy, handles structured JSON requests, records token/latency telemetry, and maps provider errors. `GroqProvider` is the only live repository provider selected by current policy. `MockProvider` supports offline tests.

## Supported capabilities

Static inspection shows structured JSON response requests, tool-capability metadata, usage normalization and provider error categories. Streaming is represented in API/SSE/WebSocket surfaces, but the main model completion path is not a verified token-streaming implementation. There is no evidence of cost accounting beyond token usage fields. Rate-limit retry/backoff exists at gateway/provider boundaries, but Groq organization TPM limits can still exhaust all approved attempts.

## Provider replacement assessment

| Target | Reuse | Required work |
|---|---|---|
| OpenAI | High | Add approved provider/config and tests; preserve `ModelGateway` contract |
| Anthropic | Medium | Adapter for message/tool/JSON differences; new provider error/usage normalization |
| Gemini | Medium | Adapter for content/tool/structured-output semantics and auth |
| Ollama | Medium-high | OpenAI-compatible adapter or local provider; process/lifecycle and model availability checks |
| vLLM | High | Use OpenAI-compatible adapter with explicit base URL/auth policy |

The correct extension design is to keep provider calls in Python. TypeScript should only select profiles, display health/usage and send context.
