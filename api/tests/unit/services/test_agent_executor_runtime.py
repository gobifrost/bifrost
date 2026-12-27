"""Chat contract coverage for the Pydantic AI loop."""

from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from pydantic_ai.messages import ModelMessage, ModelRequest
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.test import TestModel
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import RequestUsage

from src.core.principal import UserPrincipal
from src.models.contracts.agents import ToolResult
from src.models.contracts.artifacts import ModelCapabilities
from src.models.enums import MessageRole
from src.models.orm.ai_models import AIModelProfile
from src.services.agent_executor import AgentExecutor
from src.services.authorization.enforce import Caller
from src.services.llm import LLMMessage, ToolDefinition
from src.services.llm.base import LLMConfig
from src.services.llm.pydantic_client import PydanticAIClient
from src.services.model_catalog import parse_catalog


class CountingTestModel(TestModel):
    """TestModel with the pre-request token-count API used by hard budgets."""

    async def count_tokens(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> RequestUsage:
        return RequestUsage(input_tokens=10)


class CapturingTestModel(CountingTestModel):
    """Capture the exact request after Pydantic has applied instructions."""

    requests: list[list[ModelMessage]]

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.requests = []

    @asynccontextmanager
    async def request_stream(self, messages, *args, **kwargs):
        self.requests.append(messages)
        async with super().request_stream(messages, *args, **kwargs) as response:
            yield response


class UsageTestModel(CountingTestModel):
    """Provider fixture with measured input and cache counts."""

    @asynccontextmanager
    async def request_stream(self, messages, *args, **kwargs):
        async with super().request_stream(messages, *args, **kwargs) as response:
            response._usage = RequestUsage(input_tokens=105_000, cache_read_tokens=78_750)
            yield response


@pytest.fixture
def executor() -> AgentExecutor:
    return AgentExecutor(MagicMock())


@pytest.fixture(autouse=True)
def configured_chat_model():
    """Keep these runtime-contract tests focused on the Pydantic event loop."""
    profile = MagicMock(spec=AIModelProfile)
    profile.id = uuid4()
    profile.name = "Everyday"
    config = LLMConfig(provider="openai", model="test-model", api_key="test-key")
    capabilities = ModelCapabilities(tool_calling=True, source="manual")
    with (
        patch(
            "src.services.agent_executor.AIModelService.resolve_chat_profile",
            new=AsyncMock(return_value=(profile, config, capabilities)),
        ),
        patch(
            "src.services.agent_executor.AIModelService.has_assignment",
            new=AsyncMock(return_value=False),
        ),
        patch(
            "src.services.agent_executor.AIBehaviorService.get_agent_execution_mode",
            new=AsyncMock(return_value="delegated"),
        ),
        patch("src.services.agent_executor.store_chat_context_usage", new=AsyncMock()),
        patch(
            "src.services.agent_executor.authorize_agentless_ai",
            new=AsyncMock(side_effect=lambda _session, caller: caller),
        ),
        patch(
            "src.services.agent_executor.authorize_chat_execution",
            new=AsyncMock(side_effect=lambda _session, caller: caller),
        ),
    ):
        yield


@pytest.fixture
def conversation():
    value = MagicMock()
    value.id = uuid4()
    value.user_id = uuid4()
    return value


@pytest.fixture
def caller() -> Caller:
    return Caller(
        UserPrincipal(
            user_id=uuid4(),
            email="chat.operator@contoso.example",
            organization_id=uuid4(),
            is_active=True,
        ),
        None,
    )


def _saved_message(*args, **kwargs):
    return MagicMock(id=kwargs.get("message_id") or uuid4())


@pytest.mark.asyncio
@pytest.mark.parametrize("with_agent", [False, True])
async def test_queued_chat_rechecks_access_before_model_or_agent_execution(
    executor, conversation, caller, with_agent,
):
    from src.services.authorization.agent_runtime import AgentRuntimeAuthorizationError

    with (
        patch(
            "src.services.agent_executor.authorize_chat_execution",
            new=AsyncMock(side_effect=AgentRuntimeAuthorizationError("Chat access revoked")),
        ),
        patch("src.services.agent_executor.authorize_agent_execution", new_callable=AsyncMock) as agent_auth,
        patch("src.services.agent_executor.get_llm_client", new_callable=AsyncMock) as model,
        pytest.raises(AgentRuntimeAuthorizationError, match="Chat access revoked"),
    ):
        await anext(executor.chat(
            MagicMock() if with_agent else None, conversation, "Hello",
            caller=caller, run_user_id=None,
        ))

    agent_auth.assert_not_awaited()
    model.assert_not_awaited()


@pytest.mark.asyncio
async def test_chat_stream_contract_is_driven_by_pydantic_runtime(
    executor: AgentExecutor,
    conversation,
    caller: Caller,
) -> None:
    executor._save_message = AsyncMock(side_effect=_saved_message)
    executor._record_chat_tool = AsyncMock(side_effect=_saved_message)
    executor._finish_chat_tool = AsyncMock()
    executor._record_ai_usage = AsyncMock()
    executor._build_message_history = AsyncMock(
        return_value=[
            LLMMessage(role="system", content="Be useful"),
            LLMMessage(role="user", content="Hello"),
        ]
    )
    client = PydanticAIClient(
        LLMConfig(provider="openai", model="test-model", api_key="test-key")
    )

    with patch(
        "src.services.agent_executor.get_llm_client",
        new_callable=AsyncMock,
        return_value=client,
    ), patch(
        "src.services.agent_runtime.model_factory.create_agent_model",
        return_value=CountingTestModel(custom_output_text="Hello from Pydantic"),
    ), patch(
        "src.services.agent_router.AgentRouter.get_available_agents",
        new=AsyncMock(return_value=[]),
    ):
        chunks = [
            chunk
            async for chunk in executor.chat(
                None,
                conversation,
                "Hello",
                stream=True,
                enable_routing=False,
                caller=caller,
                run_user_id=None,
                chat_run_id=uuid4(),
            )
        ]

    assert "".join(chunk.content or "" for chunk in chunks if chunk.type == "delta") == (
        "Hello from Pydantic"
    )
    done = next(chunk for chunk in chunks if chunk.type == "done")
    assert done.content == "Hello from Pydantic"
    executor._record_ai_usage.assert_awaited_once()


@pytest.mark.asyncio
async def test_chat_completes_and_records_usage_at_iteration_only_limit(
    executor: AgentExecutor,
    conversation,
    caller: Caller,
) -> None:
    agent = MagicMock(
        id=uuid4(),
        name="Test Agent",
        organization_id=None,
        delegated_agents=[],
        max_iterations=1,
        max_token_budget=None,
        llm_max_tokens=None,
    )
    executor._save_message = AsyncMock(side_effect=_saved_message)
    executor._record_ai_usage = AsyncMock()
    executor._get_agent_tools = AsyncMock(return_value=[])
    executor._build_message_history = AsyncMock(
        return_value=[LLMMessage(role="system", content="Be useful")]
    )
    client = PydanticAIClient(
        LLMConfig(provider="openai", model="test-model", api_key="test-key")
    )
    # An empty model response prompts a retry, which the iteration limit rejects.
    model = CapturingTestModel(call_tools=[], custom_output_text="")

    with (
        patch(
            "src.services.agent_executor.authorize_agent_execution",
            new=AsyncMock(return_value=(caller, agent)),
        ),
        patch("src.services.agent_executor.get_llm_client", new=AsyncMock(return_value=client)),
        patch("src.services.agent_runtime.model_factory.create_agent_model", return_value=model),
    ):
        chunks = [chunk async for chunk in executor.chat(
            agent, conversation, "Hello", enable_routing=False, caller=caller,
            run_user_id=None, user_message_id=uuid4(),
        )]

    assert len(model.requests) == 1
    done = chunks[-1]
    assert (done.type, done.run_status, done.error) == ("done", "completed", None)
    assert done.content and "reached this run's limit" in done.content
    assert not any(chunk.type == "context_warning" for chunk in chunks)

    executor._save_message.assert_awaited_once()
    saved = executor._save_message.await_args.kwargs
    assert saved["role"] == MessageRole.ASSISTANT
    assert saved["content"] == done.content
    assert str(saved["message_id"]) == done.message_id

    executor._record_ai_usage.assert_awaited_once()
    recorded = executor._record_ai_usage.await_args.kwargs
    assert recorded["message_id"] == saved["message_id"]
    assert recorded["input_tokens"] == saved["token_count_input"] > 0
    assert recorded["output_tokens"] == saved["token_count_output"]


@pytest.mark.asyncio
async def test_chat_context_uses_serving_model_capacity_and_per_request_cache(
    executor: AgentExecutor,
    conversation,
    caller: Caller,
) -> None:
    executor._save_message = AsyncMock(side_effect=_saved_message)
    executor._record_ai_usage = AsyncMock()
    executor._build_message_history = AsyncMock(
        return_value=[LLMMessage(role="system", content="Be useful")]
    )
    client = PydanticAIClient(
        LLMConfig(provider="openai", model="test-model", api_key="test-key")
    )
    catalog = parse_catalog(
        {"openai": {"id": "openai", "name": "OpenAI", "models": {
            "test-model": {"id": "test-model", "name": "Test", "limit": {"context": 475_000}}
        }}},
        fetched_at=None,
        source="bundled",
    )
    with (
        patch("src.services.agent_executor.get_llm_client", new=AsyncMock(return_value=client)),
        patch("src.services.agent_executor.get_model_catalog", new=AsyncMock(return_value=catalog)),
        # The runtime's conservative limit may differ from the serving model's capacity.
        patch("src.services.agent_executor.chain_context_window", new=AsyncMock(return_value=200_000)),
        patch("src.services.agent_executor.store_chat_context_usage", new=AsyncMock()) as store,
        patch("src.services.agent_runtime.model_factory.create_agent_model", return_value=UsageTestModel(
            model_name="test-model", custom_output_text="Hello", call_tools=[]
        )),
    ):
        chunks = [chunk async for chunk in executor.chat(
            None, conversation, "Hello", stream=True, enable_routing=False, caller=caller, run_user_id=None
        )]

    context = next(chunk.context_usage for chunk in chunks if chunk.type == "context_usage")
    assert context is not None
    assert context.input_tokens == 105_000
    assert context.cache_read_tokens == 78_750
    assert context.context_window == 475_000
    store.assert_awaited_once()
    assert store.await_args.args[1:] == (conversation.id, context)


@pytest.mark.asyncio
async def test_chat_resolves_explicit_model_profile_id(
    executor: AgentExecutor,
    conversation,
    caller: Caller,
) -> None:
    profile_id = uuid4()
    profile = MagicMock(spec=AIModelProfile)
    profile.id = profile_id
    profile.name = "Pro"
    resolver = AsyncMock(
        return_value=(
            profile,
            LLMConfig(provider="openai", model="pro-model", api_key="test-key"),
            ModelCapabilities(tool_calling=True, source="manual"),
        )
    )
    executor._save_message = AsyncMock(side_effect=_saved_message)
    executor._record_ai_usage = AsyncMock()
    executor._build_message_history = AsyncMock(return_value=[LLMMessage(role="user", content="Hello")])
    client = PydanticAIClient(LLMConfig(provider="openai", model="pro-model", api_key="test-key"))

    with (
        patch("src.services.agent_executor.AIModelService.resolve_chat_profile", resolver),
        patch("src.services.agent_executor.get_llm_client", new=AsyncMock(return_value=client)) as client_factory,
        patch(
            "src.services.agent_runtime.model_factory.create_agent_model",
            return_value=CountingTestModel(custom_output_text="Hello",),
        ),
    ):
        _ = [
            chunk
            async for chunk in executor.chat(
                None,
                conversation,
                "Hello",
                stream=False,
                enable_routing=False,
                model_profile_id=profile_id,
                caller=caller,
                run_user_id=None,
            )
        ]

    resolver.assert_awaited_once_with(profile_id)
    client_factory.assert_awaited_once()
    assert client_factory.await_args.kwargs["profile_id"] == profile_id


@pytest.mark.asyncio
async def test_chat_omitted_model_profile_uses_default_resolution(
    executor: AgentExecutor,
    conversation,
    caller: Caller,
) -> None:
    profile = MagicMock(spec=AIModelProfile)
    profile.id = uuid4()
    profile.name = "Default"
    resolver = AsyncMock(
        return_value=(
            profile,
            LLMConfig(provider="openai", model="test-model", api_key="test-key"),
            ModelCapabilities(tool_calling=True, source="manual"),
        )
    )
    executor._save_message = AsyncMock(side_effect=_saved_message)
    executor._record_ai_usage = AsyncMock()
    executor._build_message_history = AsyncMock(return_value=[LLMMessage(role="user", content="Hello")])
    client = PydanticAIClient(LLMConfig(provider="openai", model="test-model", api_key="test-key"))

    with patch(
        "src.services.agent_executor.AIModelService.resolve_chat_profile",
        resolver,
    ), patch(
        "src.services.agent_executor.get_llm_client",
        new=AsyncMock(return_value=client),
    ), patch(
            "src.services.agent_runtime.model_factory.create_agent_model",
            return_value=CountingTestModel(custom_output_text="Hello",),
    ):
        _ = [
            chunk
            async for chunk in executor.chat(
                None,
                conversation,
                "Hello",
                stream=False,
                enable_routing=False,
                caller=caller,
                run_user_id=None,
            )
        ]

    resolver.assert_awaited_once_with(None)


@pytest.mark.asyncio
async def test_chat_reapplies_agent_instructions_when_stored_history_exists(
    executor: AgentExecutor,
    conversation,
    caller: Caller,
) -> None:
    executor._save_message = AsyncMock(side_effect=_saved_message)
    executor._record_ai_usage = AsyncMock()
    executor._build_message_history = AsyncMock(
        return_value=[
            LLMMessage(role="system", content="Stable triage instructions"),
            LLMMessage(role="user", content="Prior ticket"),
            LLMMessage(role="assistant", content="Prior response"),
            LLMMessage(role="user", content="Current ticket"),
        ]
    )
    client = PydanticAIClient(
        LLMConfig(provider="openai", model="test-model", api_key="test-key")
    )
    model = CapturingTestModel(custom_output_text="Current response")

    with patch(
        "src.services.agent_executor.get_llm_client",
        new_callable=AsyncMock,
        return_value=client,
    ), patch(
            "src.services.agent_runtime.model_factory.create_agent_model",
            return_value=model,
    ):
        _ = [
            chunk
            async for chunk in executor.chat(
                None,
                conversation,
                "Current ticket",
                stream=False,
                enable_routing=False,
                caller=caller,
                run_user_id=None,
            )
        ]

    instructions = [
        message.instructions
        for message in model.requests[0]
        if isinstance(message, ModelRequest) and message.instructions
    ]
    assert len(instructions) == 1
    assert instructions[0].startswith("Stable triage instructions\n\n")
    assert "shared artifact workspace" in instructions[0]


@pytest.mark.asyncio
async def test_unknown_capabilities_still_offer_agent_tools(
    executor: AgentExecutor,
    conversation,
    caller: Caller,
) -> None:
    captured: dict[str, Any] = {}

    class FakeRunStreamEvents:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration

    class FakePydanticAgent:
        def __init__(self, model, **kwargs):
            captured["toolsets"] = kwargs["toolsets"]

        def run_stream_events(self, *args, **kwargs):
            return FakeRunStreamEvents()

    profile = MagicMock(spec=AIModelProfile)
    profile.id = uuid4()
    profile.name = "Unknown"
    config = LLMConfig(provider="openai", model="test-model", api_key="test-key")
    capabilities = ModelCapabilities(source="unknown", tool_calling=False)
    agent = MagicMock()
    agent.delegated_agents = []
    agent.id = uuid4()
    agent.name = "Test Agent"
    agent.organization_id = None
    agent.max_iterations = None
    agent.max_token_budget = None
    agent.llm_max_tokens = None

    executor._save_message = AsyncMock(side_effect=_saved_message)
    executor._record_ai_usage = AsyncMock()
    executor._build_message_history = AsyncMock(
        return_value=[
            LLMMessage(role="system", content="Be useful"),
            LLMMessage(role="user", content="Hello"),
        ]
    )
    executor._get_agent_tools = AsyncMock(
        return_value=[
            ToolDefinition(
                name="wf_test",
                description="Test",
                parameters={"type": "object"},
            )
        ]
    )

    llm_client = MagicMock()
    llm_client.config = LLMConfig(
        provider="openai",
        model="test-model",
        api_key="test-key",
    )
    llm_client.provider_name = "openrouter"

    with patch(
        "src.services.agent_executor.AIModelService.resolve_chat_profile",
        new=AsyncMock(return_value=(profile, config, capabilities)),
    ), patch(
        "src.services.agent_executor.get_llm_client",
        new=AsyncMock(return_value=llm_client),
    ), patch(
            "src.services.agent_runtime.model_factory.create_agent_model",
            return_value=CountingTestModel(custom_output_text="Hello from Pydantic",),
    ), patch(
        "src.services.agent_executor.PydanticAgent",
        new=FakePydanticAgent,
    ), patch(
        "src.services.agent_executor.authorize_agent_execution",
        new=AsyncMock(return_value=(caller, agent)),
    ):
        chunks = [
            chunk
            async for chunk in executor.chat(
                agent,
                conversation,
                "Hello",
                stream=False,
                enable_routing=False,
                caller=caller,
                run_user_id=None,
            )
        ]

    assert any(chunk.type == "done" for chunk in chunks)
    toolsets = captured["toolsets"]
    assert len(toolsets) == 1
    assert toolsets[0]._definitions[0].name == "wf_test"


@pytest.mark.asyncio
async def test_chat_maps_pydantic_tool_events_to_existing_bifrost_contract(
    executor: AgentExecutor,
    conversation,
    caller: Caller,
) -> None:
    agent = MagicMock()
    agent.delegated_agents = []
    agent.id = uuid4()
    agent.name = "Ticket Agent"
    agent.max_iterations = 5
    agent.max_token_budget = 10_000
    agent.llm_model = None
    agent.llm_max_tokens = None
    agent.organization_id = uuid4()

    executor._save_message = AsyncMock(side_effect=_saved_message)
    executor._record_chat_tool = AsyncMock(side_effect=_saved_message)
    executor._finish_chat_tool = AsyncMock()
    executor._record_ai_usage = AsyncMock()
    executor._get_agent_tools = AsyncMock(
        return_value=[
            ToolDefinition(
                name="get_ticket",
                description="Get a ticket",
                parameters={
                    "type": "object",
                    "properties": {"ticket_id": {"type": "integer"}},
                    "required": ["ticket_id"],
                },
            )
        ]
    )
    executor._build_message_history = AsyncMock(
        return_value=[
            LLMMessage(role="system", content="Use tools"),
            LLMMessage(role="user", content="Check the ticket"),
        ]
    )
    executor._execute_tool = AsyncMock(
        return_value=ToolResult(
            tool_call_id="ignored-by-runtime-mapping",
            tool_name="get_ticket",
            result={"status": "open"},
            duration_ms=5,
        )
    )
    client = PydanticAIClient(
        LLMConfig(provider="openai", model="test-model", api_key="test-key")
    )

    with patch(
        "src.services.agent_executor.get_llm_client",
        new_callable=AsyncMock,
        return_value=client,
    ), patch(
            "src.services.agent_runtime.model_factory.create_agent_model",
            return_value=CountingTestModel(
            call_tools=["get_ticket"],
            custom_output_text="Ticket checked",
        ),
    ), patch(
        "src.services.agent_executor.authorize_agent_execution",
        new=AsyncMock(return_value=(caller, agent)),
    ):
        chunks = [
            chunk
            async for chunk in executor.chat(
                agent,
                conversation,
                "Check the ticket",
                stream=True,
                enable_routing=False,
                caller=caller,
                run_user_id=None,
                chat_run_id=uuid4(),
            )
        ]

    assert any(chunk.type == "tool_call" for chunk in chunks)
    assert any(chunk.type == "tool_progress" for chunk in chunks)
    assert any(chunk.type == "tool_result" for chunk in chunks), [
        (chunk.type, chunk.error) for chunk in chunks
    ]
    assert next(chunk for chunk in chunks if chunk.type == "done").content == "Ticket checked"
    executor._execute_tool.assert_awaited_once()

    contexts = [chunk.context_usage for chunk in chunks if chunk.type == "context_usage"]
    assert len(contexts) == 2
    assert all(context is not None for context in contexts)
    assert all(context.input_tokens > 0 for context in contexts if context is not None)
    persisted_total = executor._record_ai_usage.await_args.kwargs["input_tokens"]
    assert persisted_total == sum(context.input_tokens for context in contexts if context)
    assert contexts[-1].input_tokens < persisted_total


@pytest.mark.asyncio
async def test_chat_uses_persisted_user_message_without_duplication(
    executor: AgentExecutor,
    conversation,
    caller: Caller,
) -> None:
    user_message_id = uuid4()

    executor._save_message = AsyncMock(side_effect=_saved_message)
    executor._record_chat_tool = AsyncMock(side_effect=_saved_message)
    executor._finish_chat_tool = AsyncMock()
    executor._record_ai_usage = AsyncMock()
    executor._build_message_history = AsyncMock(
        return_value=[
            LLMMessage(role="system", content="Be useful"),
            LLMMessage(role="user", content="Prior message"),
        ]
    )
    router = MagicMock()
    router.parse_mention = AsyncMock(return_value=None)
    router.get_available_agents = AsyncMock(return_value=[])
    router.strip_mention = MagicMock(side_effect=lambda text: text)
    client = PydanticAIClient(
        LLMConfig(provider="openai", model="test-model", api_key="test-key")
    )

    with patch(
        "src.services.agent_router.AgentRouter",
        return_value=router,
    ), patch(
        "src.services.agent_executor.get_llm_client",
        new_callable=AsyncMock,
        return_value=client,
    ), patch(
            "src.services.agent_runtime.model_factory.create_agent_model",
            return_value=CountingTestModel(custom_output_text="Hello from Pydantic",),
    ):
        chunks = [
            chunk
            async for chunk in executor.chat(
                None,
                conversation,
                "Current message",
                stream=True,
                enable_routing=True,
                user_message_id=user_message_id,
                caller=caller,
                run_user_id=None,
                chat_run_id=uuid4(),
            )
        ]

    user_persistence_calls = [
        call for call in executor._save_message.await_args_list if call.kwargs.get("role") == MessageRole.USER
    ]
    assert user_persistence_calls == []
    done = next(chunk for chunk in chunks if chunk.type == "done")
    assert done.message_id is not None
    assert next(call for call in executor._save_message.await_args_list if call.kwargs.get("role") == MessageRole.ASSISTANT)


@pytest.mark.asyncio
async def test_chat_reports_pre_chain_failure_without_masking(
    executor: AgentExecutor,
    conversation,
    caller: Caller,
) -> None:
    message = "Model profile 'Everyday' is not configured for PDF input."
    with patch(
        "src.services.agent_executor.AIModelService.resolve_chat_profile",
        new=AsyncMock(side_effect=ValueError(message)),
    ):
        chunks = [
            chunk
            async for chunk in executor.chat(
                None,
                conversation,
                "Hello",
                stream=True,
                enable_routing=False,
                caller=caller,
                run_user_id=None,
            )
        ]

    error = next(chunk for chunk in chunks if chunk.type == "error")
    assert error.error == message
    assert error.run_status == "failed"
