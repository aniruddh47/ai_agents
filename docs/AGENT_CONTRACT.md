# Agent Contract

Every agent must use the shared `BaseAgent` and accept `TaskRequest`:

```python
request = TaskRequest(
    task_id="task-001",
    agent_id="my_agent",
    task="Describe the required work",
    input_data={},
    context={},
    priority="normal",
    model_profile="general",
)
response = await agent.execute(request)
```

The response is always an `AgentResponse` containing `task_id`, `agent_id`, `status`, `model_used`, `result`, `artifacts`, `errors`, and `execution_time`.

## Required package layout

```text
agent_name/
├── __init__.py       # public exports
├── agent.py          # BaseAgent implementation
├── config.py         # non-secret agent configuration
├── schemas.py        # agent-specific Pydantic models
├── prompts.py        # prompt templates
├── tools.py          # validated tool definitions
├── workflow.py       # future LangGraph graph boundary
├── utils.py          # pure helpers
├── tests/
│   ├── test_agent.py
│   └── test_tools.py
└── README.md
```

Use the gateway injected into the agent. Never place API keys, model IDs, LiteLLM calls, or provider-specific code in an individual agent. Keep tools deterministic and unit-testable. Register the agent in `backend/main.py` or a dedicated registry module with an `AgentMetadata` record.

