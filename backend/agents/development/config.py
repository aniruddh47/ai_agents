"""Mantis Development Agent policy configuration."""

AGENT_ID = "A06"
APPLICATION_NAME = "Mantis"
MODEL_PROFILE = "reasoning"
# The model ID is selected from the configured profile at runtime. Keep this
# module provider-neutral; adapters own provider/model-specific constraints.
MODEL_ID: str | None = None
MAX_CONTEXT_CHARS = 12_000
SUPPORTED_MODES = ("ask", "plan", "edit", "agent")

