"""Mantis Development Agent policy configuration."""

AGENT_ID = "A06"
APPLICATION_NAME = "Mantis"
MODEL_PROFILE = "reasoning"
MODEL_ID = "openai/gpt-oss-20b"
# Groq's on-demand models have an 8K input-token-per-minute base limit. Keep
# project context bounded; the agent can fetch focused file ranges with tools.
MAX_CONTEXT_CHARS = 5_000
SUPPORTED_MODES = ("ask", "plan", "edit", "agent")

