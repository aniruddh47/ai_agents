import pytest

from backend.agents.development.router import IntentRouter
from backend.core.config import Settings, get_model_catalog
from backend.providers.mock_provider import MockProvider
from backend.providers.model_gateway import ModelGateway


@pytest.mark.asyncio
@pytest.mark.parametrize("message", ["good", "thanks", "ok", "hello"])
async def test_trivial_messages_are_chat_without_model_call(message):
    provider = MockProvider()
    router = IntentRouter(ModelGateway(provider, settings=Settings(model_max_retries=0), catalog=get_model_catalog()))
    decision = await router.classify(message)
    assert decision.intent == "chat"
    assert provider.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("message", ["thanks bhai", "thanks bro", "good bhai"])
async def test_hinglish_acknowledgements_are_chat_without_model_call(message):
    provider = MockProvider()
    router = IntentRouter(ModelGateway(provider, settings=Settings(model_max_retries=0), catalog=get_model_catalog()))
    assert (await router.classify(message)).intent == "chat"
    assert provider.calls == []


@pytest.mark.asyncio
async def test_router_identifies_question_and_edit_without_model_call():
    provider = MockProvider()
    router = IntentRouter(ModelGateway(provider, settings=Settings(model_max_retries=0), catalog=get_model_catalog()))
    assert (await router.classify("What does main.py do?")).intent == "question"
    assert (await router.classify("check and the project and tell me about it")).intent == "question"
    assert (await router.classify("Add validation to main.py")).intent == "small_edit"
    assert (await router.classify("Build a todo CLI app")).intent == "multi_step_task"
    assert (await router.classify("Create a basic multi-file web project with index.html and styles.css")).intent == "multi_step_task"
    assert (await router.classify("Work on UI/login.html and add client-side validation")).intent == "small_edit"
    assert (await router.classify("make some changes in main.py")).intent == "ambiguous"
    assert (await router.classify("bhai main.py me kuch badal do")).intent == "ambiguous"
    assert provider.calls == []


def test_ambiguous_fallback_does_not_offer_a_mode_menu():
    router = IntentRouter()
    decision = __import__("asyncio").run(router.classify("something unrelated", use_model=False))
    assert decision.intent == "ambiguous"
    assert "explanation, a plan" not in (decision.question or "").lower()


@pytest.mark.asyncio
async def test_router_detects_hinglish_written_in_latin_script():
    router = IntentRouter()
    decision = await router.classify("Terminal mein yeh error kyun aaya?")
    assert decision.language == "hinglish"


@pytest.mark.asyncio
async def test_router_uses_structured_model_for_unclassified_request():
    provider = MockProvider(scripted_responses=[{"content": '{"intent":"question","reason":"needs explanation"}'}])
    router = IntentRouter(ModelGateway(provider, settings=Settings(model_max_retries=0), catalog=get_model_catalog()))
    decision = await router.classify("Could this be improved for maintainability?")
    assert decision.intent == "question"
    assert len(provider.calls) == 1


@pytest.mark.asyncio
async def test_explanation_question_does_not_spend_a_model_call_on_classification():
    provider = MockProvider()
    router = IntentRouter(ModelGateway(provider, settings=Settings(model_max_retries=0), catalog=get_model_catalog()))
    decision = await router.classify("Could you explain the login validation?")
    assert decision.intent == "question"
    assert provider.calls == []
