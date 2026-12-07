"""Small proof-of-concept agent using only the common gateway."""

from backend.core.base_agent import BaseAgent
from backend.core.schemas import AgentResponse, TaskRequest


class SampleAgent(BaseAgent):
    agent_id = "sample_agent"

    async def run(self, request: TaskRequest) -> AgentResponse:
        model_response = await self.gateway.complete(
            [
                {
                    "role": "system",
                    "content": "You are the Phase 1 sample agent. Respond concisely and use only the supplied task.",
                },
                {"role": "user", "content": request.task},
            ],
            profile=request.model_profile or "general",
        )
        return AgentResponse(
            task_id=request.task_id,
            agent_id=self.agent_id,
            status="success",
            model_used=model_response.model_used,
            result={"content": model_response.content, "input_data": request.input_data},
            execution_time=0,
        )

