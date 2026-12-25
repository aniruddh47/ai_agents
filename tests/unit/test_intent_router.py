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
    assert (await router.classify("make some changes in main.py")).intent == "ambiguous"
    assert (await router.classify("bhai main.py me kuch badal do")).intent == "ambiguous"
    assert provider.calls == []


@pytest.mark.asyncio
async def test_router_detects_hinglish_written_in_latin_script():
    router = IntentRouter()
    decision = await router.classify("Terminal mein yeh error kyun aaya?")
    assert decision.language == "hinglish"
@pytest.mark.parametrize("message", [
    "check git status",
    "show repository status",
    "check working tree status",
    "Check the current Git branch and working tree status.",
    "Show the staged diff and unstaged diff statistics",
    "List recent commits and summarize changed files",
    "Show recent commits",
    "Retrieve the latest 10 commits",
    "Show Git commit history",
    "List the last 10 commits",
    "Compare branches main and feature/login",
    "List Git branches",
    "Show local branches",
    "Show staged and unstaged changes",
    "Show unstaged and staged changes",
])
async def test_repository_status_is_not_agent_task_status(message):
    decision = await IntentRouter().classify(message, use_model=False)
    assert decision.intent == "question"
    assert decision.control == "none"
    assert decision.task_kind == "git_inspection"


@pytest.mark.asyncio
@pytest.mark.parametrize("message", [
    "What is the status of my running task?",
    "How is my task progressing?",
])
async def test_explicit_task_status_remains_agent_task_status(message):
    decision = await IntentRouter().classify(message, use_model=False)
    assert decision.intent == "question"
    assert decision.control == "status"


@pytest.mark.asyncio
@pytest.mark.parametrize("message", [
    "Create a Git branch named feature/login",
    "Commit the staged changes",
    "Stage the modified files",
])
async def test_git_mutations_are_not_misreported_as_inspection(message):
    decision = await IntentRouter().classify(message, use_model=False)
    assert decision.task_kind != "git_inspection"


@pytest.mark.asyncio
async def test_router_uses_structured_model_for_unclassified_request():
    provider = MockProvider(scripted_responses=[{"content": '{"intent":"question","reason":"needs explanation"}'}])
    router = IntentRouter(ModelGateway(provider, settings=Settings(model_max_retries=0), catalog=get_model_catalog()))
    decision = await router.classify("Could this be improved for maintainability?")
    assert decision.intent == "question"
    assert len(provider.calls) == 1
