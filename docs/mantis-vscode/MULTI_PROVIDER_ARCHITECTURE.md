# Multi-Provider LLM Architecture

Status: Phase 0 architectural requirement. This document is based on static inspection of the current repository. It does not activate a provider, install dependencies, execute tests, or make external LLM requests.

## 1. Permanent design principles

1. Agent business logic, workspace management, editing, terminal integration, approval flow and VS Code integration must not depend on Groq, Anthropic, OpenAI, Gemini, Moonshot, Ollama or vLLM names.
2. Only the backend may issue AI requests. React browser views, Electron renderers and future VS Code Webviews must never receive provider credentials or call a provider SDK directly.
3. Provider selection is configuration and policy. It is not automatic cross-provider fallback. Fallback remains disabled by default to avoid unexpected cost, model changes and source-code transfer.
4. Every model has explicit capabilities. The agent must ask the gateway whether a capability is available instead of assuming that a provider or OpenAI-compatible endpoint supports it.
5. Normalized internal requests, responses, usage, errors, cancellation and retry decisions are the only contracts consumed by agents.
6. The current Groq and GPT-OSS-20B path remains the default until a future change is explicitly configured, approved and tested.

## 2. Existing architecture

Current runtime path:

    DevelopmentAgent / EditService / AgentLoop
      -> ModelGateway
      -> GroqProvider or legacy BaseProvider
      -> LiteLLM
      -> Groq OpenAI-compatible endpoint

There are two provider abstractions in the repository:

- backend/providers/base_provider.py: legacy BaseProvider with one abstract async complete(ProviderRequest) method.
- backend/providers/adapters.py: newer LLMAdapter contract with generate(messages, tools, limits), NormalizedResponse, OpenAICompatibleAdapter, GroqAdapter and MockAdapter.

The ModelGateway currently imports GroqProvider directly and constructs it when no provider is injected. It enforces Groq in ModelCatalog.profile and rejects any profile whose provider is not groq. The adapter layer is therefore a useful foundation, but it is not yet the single runtime provider registry.

Current core schemas are also narrow:

- ProviderRequest: model_id, messages, response_format, tools, tool_choice and timeout.
- ProviderResponse: content, model, TokenUsage, tool_calls and raw.
- TokenUsage: prompt_tokens, completion_tokens and total_tokens.
- ModelProfile: name, model_id, provider, purpose, approved, supports_json and supports_tools.
- ProviderConfig: name, base_url, api_key_env, models, supports_tools, approved_for_repo_code and priority.

These contracts do not yet represent streaming chunks, multimodal content, cached tokens, cost, context windows, cancellation handles, reasoning controls or a complete capability matrix.

## 3. Current hardcoded-provider inventory

| Location | Current coupling | Required future direction |
|---|---|---|
| backend/core/config.py ModelProfile | default provider is groq; profile approval rejects provider values other than groq | validate against registered provider policy, not a literal |
| backend/core/config.py Settings | model_provider defaults to groq; only groq_api_key is a first-class credential; live-configured property checks Groq | introduce provider credential references and a provider-neutral health contract |
| backend/providers/model_gateway.py | imports GroqProvider; constructs it by default; only Groq accepted; fallback checks Groq | provider registry/factory selected by provider name and policy |
| backend/providers/groq_provider.py | LiteLLM model prefix groq/, Groq URL, Groq key and Groq model-list endpoint | keep as one adapter behind a generic interface |
| backend/providers/adapters.py | GroqAdapter has hardcoded Groq URL and GROQ_API_KEY; OpenAICompatibleAdapter assumes chat-completions-compatible kwargs | retain adapters but add capability/error/stream/cost normalization |
| backend/main.py | imports GroqProvider and tests provider instance type for worker mode/startup health | ask gateway/provider registry for provider capabilities |
| backend/agents/development/config.py | MODEL_ID is openai/gpt-oss-20b | make profile/model selection configuration-driven |
| backend/services/edit_service.py | user-facing failure text names GPT-OSS | report selected provider/model from normalized metadata, or use provider-neutral text |
| backend/agents/development/README.md and docs/mantis/* | documentation names Groq/GPT-OSS as if permanent | retain current-state notes but link to this architecture and avoid hardcoding future behavior |
| frontend/mantis/src/App.tsx | settings display is hardcoded to GPT-OSS 20B through Groq | render provider/model profiles returned by backend |
| frontend/mantis/src/components/RuntimeStatus.tsx and test | label is Groq API | use backend provider display name and capability/health state |
| frontend/mantis/src/components/ProductivityPanel.tsx | help text says GPT-OSS 20B through Groq | use runtime metadata or neutral Mantis description |
| backend/services/code_runner.py, terminal_service.py, git_service.py, execution_service.py and lsp_service.py | environment allowlists name current and anticipated provider keys | keep explicit secret filtering, but source names from a central secret policy |
| configs/models.yaml and providers.yaml | all configured live profiles are Groq and current model IDs | add providers/models only through reviewed configuration and adapters |

The OpenAI-shaped model ID openai/gpt-oss-20b does not mean that OpenAI is the active provider. The current provider is Groq; the model is addressed through Groq's OpenAI-compatible surface.

## 4. Provider-independent internal interfaces

The following is the target contract. It is an architectural design, not a claim that every method already exists.

### 4.1 Request and message types

    Message =
      role: system | developer | user | assistant | tool
      content: text | list of text/image/audio/document blocks
      name?: string
      tool_call_id?: string
      metadata?: safe provider-neutral metadata

    LLMRequest =
      request_id
      model_id
      provider_id
      messages
      system_instructions
      tools
      tool_choice
      response_format
      multimodal_inputs
      generation:
        temperature?, top_p?, max_tokens?, stop?, reasoning_effort?
      stream: boolean
      context_budget
      timeout
      cancellation_token
      metadata

System instructions must be represented separately from ordinary repository/user content even if an adapter has to merge them for a target API. Repository text remains untrusted data.

### 4.2 Response, streaming and tools

    LLMResponse =
      provider_id
      model_id
      content_blocks
      text
      tool_calls
      finish_reason
      usage
      cost
      request_id
      raw_provider_metadata: redacted/optional

    LLMStreamEvent =
      request_started | text_delta | reasoning_delta | tool_call_delta
      usage_update | provider_warning | completed | failed | cancelled

Tool calls use a normalized name, call ID and JSON arguments. The adapter validates/normalizes provider-specific tool-call shapes; agent code never parses a Groq/OpenAI/Anthropic response object.

### 4.3 Capabilities

    ModelCapabilities =
      chat_completion
      streaming
      tool_calling
      structured_output
      system_instructions
      multimodal_text
      vision
      audio
      reasoning_controls
      prompt_caching
      token_usage
      cached_token_usage
      cost_estimation
      request_cancellation
      max_context_tokens
      max_output_tokens
      supported_content_types
      supported_tool_choice_modes

Capability values must be tri-state where necessary: supported, unsupported or unknown. Unknown means the agent must use a safe compatibility path or ask for configuration; it must not optimistically send unsupported parameters.

### 4.4 Usage and cost

    TokenUsage =
      input_tokens
      output_tokens
      total_tokens
      cached_input_tokens?
      reasoning_tokens?
      provider_reported_fields

    CostInfo =
      currency
      input_cost?
      output_cost?
      cached_input_cost?
      reasoning_cost?
      total_cost?
      price_source
      estimate: boolean

Token and cost accounting must be optional and provider-neutral. Missing provider fields are null/unknown, not zero unless the adapter can prove zero. Conversation history may retain sanitized usage metadata but never credentials or raw authorization headers.

### 4.5 Errors, retry and cancellation

    NormalizedProviderError =
      category: auth | permission | invalid_request | rate_limit
                | timeout | unavailable | unsupported | context_overflow
                | invalid_response | network | cancelled | unknown
      provider_id
      model_id
      retryable
      retry_after_seconds?
      safe_message
      provider_request_id?

The gateway owns retry budgets and backoff. The agent owns task-level policy. Automatic cross-provider fallback is false unless an explicit, audited request enables a particular fallback policy. Cancellation must propagate from UI to backend task to gateway request and adapter transport; a cancelled request must not be retried.

## 5. Model capability matrix

The matrix distinguishes configured/static evidence from runtime verification. Phase 0 performs no live calls, so unknown capabilities stay unknown.

| Provider/model | Current config | Chat | Streaming | Tools | Structured output | Vision/multimodal | Reasoning controls | Token/cached usage | Cancellation | Status |
|---|---|---|---|---|---|---|---|---|---|---|
| Groq / openai/gpt-oss-20b | reasoning/planning; approved | configured | unknown | configured true | configured true | unknown | unknown | basic usage only; cached unknown | timeout exists; transport cancellation incomplete | current/default |
| Groq / qwen/qwen3.8-27b | general/coding; approved | configured | unknown | configured true | configured true | unknown | unknown | basic usage only; cached unknown | timeout exists; transport cancellation incomplete | current alternative |
| Mock adapter | test-only | supported by scripted responses | not modeled | normalized tool calls possible | test-dependent | unsupported/not modeled | unsupported | synthetic basic usage | test cancellation path only | active for tests |
| OpenAI | not enabled | unknown until adapter test | unknown | unknown until capability probe/config | unknown | unknown | unknown | unknown | unknown | future |
| Anthropic Claude | not enabled | unknown until adapter test | unknown | unknown until native adapter test | unknown/adapter-specific | unknown | unknown | unknown | unknown | future |
| Google Gemini | not enabled | unknown | unknown | unknown | unknown | unknown | unknown | unknown | unknown | future |
| Moonshot AI | not enabled | depends on endpoint/adapter | unknown | unknown | unknown | unknown | unknown | unknown | unknown | future |
| Ollama | not enabled | depends on local model | depends on local API | depends on model/API | depends on model/API | depends on model | depends on model | local accounting may be unavailable | local transport dependent | future |
| vLLM | not enabled | depends on served API | depends on server | depends on served model | depends on server/model | depends on model | depends on model | server-reported or estimated | HTTP cancellation required | future |

Configuration flags are declarations, not proof. A provider adapter must expose capability metadata, and tests using mock adapters must cover both supported and unsupported capabilities.

## 6. Configuration strategy

Use three explicit layers:

1. Provider definitions: provider ID, adapter type, base URL, credential reference, allowed model IDs, default timeout, policy flags and capability discovery strategy.
2. Model definitions: model ID, provider ID, display name, context/output limits, capabilities or capability source, pricing metadata, approval status and data-classification policy.
3. Profile definitions: general/coding/reasoning/planning profile maps to one approved provider/model pair and generation policy.

Example shape, not a request to edit configuration now:

    providers:
      groq:
        adapter: groq
        credential_env: GROQ_API_KEY
        enabled: true
        cross_provider_fallback: false
      anthropic:
        adapter: anthropic
        credential_env: ANTHROPIC_API_KEY
        enabled: false
      openai:
        adapter: openai
        credential_env: OPENAI_API_KEY
        enabled: false
      ollama:
        adapter: ollama
        base_url: http://127.0.0.1:11434
        credential_env: null
        enabled: false

    models:
      - id: openai/gpt-oss-20b
        provider: groq
        approved: true
        capabilities_source: configured
      - id: claude-...
        provider: anthropic
        approved: false
        capabilities_source: adapter

Provider/model selection must fail closed when a provider is disabled, a model is not allowlisted, credentials are absent, a capability is required but unsupported, or repository-code policy does not approve the data route.

## 7. Credential and data security

- Keep keys in environment variables, OS secret storage or the extension host's SecretStorage; never in React/Webview code, frontend bundles, conversation messages, task prompts, run events or logs.
- The backend should receive a provider ID/model ID, not a raw key from a Webview.
- Never return provider authorization headers or raw SDK exceptions. Continue using redaction before diagnostics, persistence and error display.
- Maintain a central provider-secret-name registry so process environment filtering covers future provider keys without scattering literals.
- For company source code, require explicit provider/data-classification approval before enabling a provider. Local Ollama/vLLM may reduce external transmission but still require local process and model trust.
- Keep provider health output to safe metadata: provider ID, model ID, capability status, latency/category and sanitized request ID.

## 8. Provider switching workflow

Provider switching is an explicit configuration/review operation:

1. Add a disabled provider definition and adapter.
2. Add model definitions and capability metadata.
3. Add credential reference without reading or printing its value.
4. Add adapter normalization tests using mock responses.
5. Add provider-specific contract tests for chat, tools, structured output, streaming, errors, usage and cancellation where supported.
6. Approve only the intended provider/model/profile for repository code.
7. Set the selected profile/provider in configuration.
8. Run offline tests with MockAdapter.
9. Perform a separately approved live smoke test with synthetic non-confidential input; not part of Phase 0.
10. Verify browser/Electron/VS Code clients still call only Mantis backend routes.
11. Keep fallback disabled unless a documented policy explicitly names a safe alternate route and cost/data approval.

Changing provider must not change agent workflow node names, workspace service, edit/checkpoint rules, terminal policy, conversation schema or VS Code message protocol.

## 9. Token, cache and cost management

Current implementation tracks prompt/completion/total tokens only. Cached tokens, reasoning tokens and cost are not standardized. Future work should:

- normalize provider usage into input/output/cached/reasoning/total fields;
- store price metadata by provider/model and a pricing-version timestamp;
- distinguish provider-reported cost from local estimate;
- enforce context and output budgets before request construction;
- report usage to the backend/UI without leaking prompts or keys;
- preserve cached-token fields as nullable;
- avoid automatic retries that duplicate billable requests unless the error category is safe and the retry budget allows it;
- show model/provider and usage in task metadata, with organization policy controls for cost display;
- make caching explicit and provider-scoped; never assume prompt caching exists.

## 10. Anthropic Claude integration requirements

Create an AnthropicAdapter behind the generic contract. It must translate system instructions, message content blocks, tool definitions/tool results, stop reasons, streaming events and usage fields. It must normalize Anthropic content blocks and tool-use IDs into LLMResponse/LLMStreamEvent, map prompt-cache usage if exposed, support cancellation through the chosen HTTP client, and classify auth/overload/rate-limit/context errors. Add model IDs, context/output limits, tool/vision/structured-output capability metadata and credential reference. No agent workflow or workspace code should import an Anthropic SDK.

## 11. OpenAI integration requirements

Decide explicitly whether the adapter targets Chat Completions, Responses API or both. Normalize system/developer messages, tool calls, JSON/structured output, streaming deltas, reasoning usage and request cancellation. Do not infer that a model ID containing openai means the OpenAI provider; provider ID remains explicit. Add OpenAI key storage/SecretStorage integration, model allowlist, pricing/cached-token metadata and provider-specific tests. OpenAI-compatible endpoints such as vLLM, Moonshot or other gateways may reuse the transport adapter only when their actual capabilities are declared and tested.

## 12. Local model integration requirements

For Ollama and vLLM, add explicit local adapters/configuration. Validate base URL, process reachability and model availability without exposing local paths or environment secrets. Treat tool calling, JSON schema output, vision, streaming and context limits as model-specific. Add server shutdown/ownership rules only if Mantis starts the process; otherwise health-check an externally managed local service. Local does not mean trusted automatically: keep workspace permissions, redaction, approval and audit logging.

## 13. Required future modifications

These are planned changes, not Phase 0 implementation:

- Replace literal Groq checks in ModelCatalog, Settings and ModelGateway with a provider registry and policy evaluator.
- Make ModelGateway construct adapters from ProviderCatalog and a factory; remove direct GroqProvider construction from application lifecycle.
- Expand core schemas with normalized messages/content blocks, capabilities, streaming events, usage/cost, cancellation and normalized errors.
- Make BaseProvider and LLMAdapter converge on one public gateway contract; keep compatibility wrappers during migration.
- Move provider-specific health/model listing into adapters with safe metadata.
- Remove GPT-OSS/Groq hardcoded UI/help strings; render backend-provided provider/model/profile metadata.
- Replace provider-specific edit failure text with normalized model/provider-safe messages.
- Centralize credential names and environment filtering.
- Add mock adapters for supported/unsupported capability combinations and scripted streaming/errors.
- Add offline contract tests proving agent logic, edit workflow, workspace policy and approval system behave identically with MockAdapter.
- Add provider contract suites for Anthropic and OpenAI only when those adapters are explicitly enabled.
- Add a no-fallback policy object with explicit data route, cost and authorization checks.
- Preserve current Groq/GPT-OSS configuration as the default approved path.

## 14. Phase 0 acceptance criteria

Phase 0 is complete only when documentation and static design show:

- provider-specific code is confined to adapters/configuration/health normalization;
- agent business logic contains no provider SDK imports or provider-specific response parsing;
- ModelGateway is the sole AI boundary;
- capability checks exist conceptually and are represented in the configuration contract;
- provider keys are backend-only and excluded from logs/history/Webviews;
- default fallback is disabled;
- MockAdapter can represent success, tool call, structured output, stream, unsupported capability, rate limit, timeout and cancellation cases;
- current Groq/GPT-OSS remains preserved;
- Anthropic, OpenAI, Moonshot, Gemini, Ollama and vLLM future changes are documented without activation;
- VS Code communicates with Mantis backend only for AI requests;
- no live external API call is made during Phase 0.

## 15. Evidence references

- backend/providers/base_provider.py
- backend/providers/adapters.py
- backend/providers/model_gateway.py
- backend/providers/groq_provider.py
- backend/providers/mock_provider.py
- backend/providers/errors.py
- backend/core/config.py
- backend/core/schemas.py
- backend/main.py
- backend/agents/development/config.py
- backend/services/edit_service.py
- configs/models.yaml
- configs/providers.yaml
- frontend/mantis/src/services/api.ts
- frontend/mantis/src/App.tsx
- frontend/mantis/src/components/RuntimeStatus.tsx
- frontend/mantis/src/components/ProductivityPanel.tsx
- docs/mantis/ARCHITECTURE.md
- docs/mantis/DEVELOPMENT.md

