"""Central registry for discoverable agents."""

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class AgentMetadata:
    agent_id: str
    name: str
    description: str
    status: str
    implementation: str


class AgentRegistry:
    def __init__(self) -> None:
        self._agents: dict[str, tuple[AgentMetadata, Any | None]] = {}

    def register(self, metadata: AgentMetadata, agent: Any | None = None) -> None:
        self._agents[metadata.agent_id] = (metadata, agent)

    def list(self) -> list[AgentMetadata]:
        return [entry[0] for entry in self._agents.values()]

    def get(self, agent_id: str) -> Any | None:
        entry = self._agents.get(agent_id)
        return entry[1] if entry else None

