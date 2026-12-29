from datetime import datetime, timezone

from backend.agents.development.schemas import Conversation, ConversationMessage
from backend.services.postgres_services import PostgresConversationService


def test_postgres_conversation_history_matches_sqlite_contract():
    service = object.__new__(PostgresConversationService)
    now = datetime.now(timezone.utc)
    service.get_for_workspace = lambda conversation_id, workspace_id: Conversation(
        conversation_id=conversation_id,
        title="test",
        workspace_id=workspace_id,
        created_at=now,
        updated_at=now,
        messages=[
            ConversationMessage(message_id="1", role="user", content="previous question", created_at=now),
            ConversationMessage(message_id="2", role="assistant", content="previous answer", created_at=now),
        ],
    )

    history = service.relevant_messages(
        "conversation-1",
        "workspace-1",
        current_message="current question",
        supplied=[{"role": "user", "content": "current question"}],
    )

    assert history == [
        {"role": "user", "content": "previous question"},
        {"role": "assistant", "content": "previous answer"},
    ]
