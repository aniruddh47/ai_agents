# Development Guidelines

- Use Python 3.12.x and the repository `.venv`.
- Install pinned dependencies with `python -m pip install -r requirements.txt`.
- Keep changes on the assigned feature branch; do not merge, rebase, commit, or push another developer's branch.
- Add unit tests beside each agent and keep them offline by injecting `MockProvider`.
- Use synthetic data for cloud tests. Never log `GROQ_API_KEY` or place `.env` in Git.
- Add new provider/model support only through reviewed gateway and configuration changes.
- Keep request and response contracts backward-compatible. Prefer additive schema changes.

## Agent implementation checklist

1. Copy the standard package layout.
2. Implement `BaseAgent.run` and validate agent-specific input with Pydantic.
3. Select a configured profile; do not hardcode a provider model ID.
4. Add tests for success, invalid input, tool behavior, and gateway failures.
5. Register metadata and document ownership, inputs, outputs, and limitations.

