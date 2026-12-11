"""Unit tests for AutonomousAgentExecutor."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from pydantic_ai.usage import RunUsage
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

from tests.unit.services.agent_runtime_fakes import LegacyMockModel
from src.core.constants import SYSTEM_USER_EMAIL, SYSTEM_USER_ID
from src.core.principal import UserPrincipal
from src.models.contracts.executions import WorkflowExecutionResponse
from src.models.enums import ExecutionStatus
from src.models.orm.agent_runs import AgentRun
from src.repositories.knowledge import KnowledgeDocument
from src.services.agent_runtime import AgentRunBudget, BifrostToolset
from src.services.authorization.enforce import Caller
from src.services.authorization.agent_runtime import AgentRuntimeAuthorizationError
from src.services.execution.agent_helpers import find_delegated_agent
from src.services.agent_runtime.toolset import (
    detached_code_mode_tool_results,
    get_code_mode_tool_result_scope,
    unbounded_model_tool_results,
)
from src.services.execution.autonomous_agent_executor import (
    ActingUser,
    AutonomousAgentExecutor,
    DELEGATION_TIMEOUT_SECONDS,
    DelegationOutcome,
    MAX_DELEGATION_DEPTH,
    ToolError,
    _bounded_timeout_receipt,
    _parse_structured_output,
    format_delegation_timeout_receipt,
)
from src.services.llm.base import LLMConfig, LLMResponse, ToolCallRequest, ToolDefinition


UUID_SYSTEM_USER = UUID(SYSTEM_USER_ID)


def _canonical_caller(data: Caller | dict | None, *, fallback_organization_id=None) -> Caller:
    """Build verified-looking test input; production always reloads it at a boundary."""
    if isinstance(data, Caller):
        return data
    data = data or {}
    user_id = UUID(str(data.get("user_id") or uuid4()))
    organization_id = data.get("organization_id", fallback_organization_id)
    return Caller(
        UserPrincipal(
            user_id=user_id,
            email=str(data.get("email") or "operator@contoso.example"),
            name=str(data.get("name") or "Operator"),
            organization_id=(
                UUID(str(organization_id)) if organization_id is not None else None
            ),
            is_active=True,
            is_superuser=bool(data.get("is_superuser", False)),
            is_external=bool(data.get("is_external", False)),
            is_provider_org=bool(data.get("is_provider_org", False)),
        ),
        None,
    )


def _acting_from_test_data(user_id, data, agent) -> ActingUser:
    """Test fixture for persisted actor facts; never a production authority source."""
    data = data or {}
    organization_id = data.get("organization_id", agent.organization_id)
    return ActingUser(
        user_id=str(user_id or data.get("user_id") or SYSTEM_USER_ID),
        email=str(data.get("email") or SYSTEM_USER_EMAIL),
        name=str(data.get("name") or agent.name),
        organization_id=(UUID(str(organization_id)) if organization_id is not None else None),
        is_platform_admin=bool(data.get("is_superuser", False)),
        is_external=bool(data.get("is_external", False)),
        is_provider_org=bool(data.get("is_provider_org", False)),
    )


def _tool(name: str) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        description=f"Test tool {name}",
        parameters={"type": "object", "properties": {}},
    )


def _redis_with_transactional_pipeline() -> MagicMock:
    """Redis double whose queued transaction commands are synchronous."""
    redis = MagicMock()
    pipeline = MagicMock()
    pipeline.xadd = MagicMock()
    pipeline.expire = MagicMock()
    pipeline.execute = AsyncMock(return_value=["1-0", True])
    pipeline.__aenter__ = AsyncMock(return_value=pipeline)
    pipeline.__aexit__ = AsyncMock(return_value=False)
    redis.pipeline = MagicMock(return_value=pipeline)
    redis.delete = AsyncMock()
    redis.get = AsyncMock(return_value=None)
    return redis


def test_timeout_receipt_keeps_only_sanitized_terminal_tool_evidence() -> None:
    """A timeout receipt contains finished tool facts, never prompts or LLM text."""
    executor = AutonomousAgentExecutor(MagicMock())
    executor._pending_steps = [
        {
            "id": "completed-step",
            "step_number": 1,
            "type": "tool_result",
            "content": {
                "tool_name": "read_device",
                "result": "device reachable",
                "execution_id": "exec-1",
                "child_run_id": "child-1",
            },
        },
        {
            "id": "failed-step",
            "step_number": 2,
            "type": "tool_error",
            "content": {
                "tool_name": "apply_patch",
                "error": "access denied",
            },
        },
        {
            "id": "unfinished-step",
            "step_number": 3,
            "type": "tool_call",
            "content": {
                "tool_name": "restart_service",
                "arguments": {"secret": "must not leak"},
            },
        },
        {
            "id": "llm-step",
            "step_number": 4,
            "type": "llm_response",
            "content": {"content": "must not leak", "tool_calls": []},
        },
    ]
    executor._finalized_delegation_outcomes = [
        DelegationOutcome(
            child_run_id=uuid4(),
            agent_name="Nested Specialist",
            status="completed",
            output="nested completed receipt",
            error=None,
            duration_ms=10,
        )
    ]

    receipt = format_delegation_timeout_receipt("Slow Specialist", executor)

    assert "Delegation to Slow Specialist timed out after 600s" in receipt
    assert "completed step completed-step (read_device)" in receipt
    assert "device reachable" in receipt
    assert "execution_id=exec-1" in receipt
    assert "child_run_id=child-1" in receipt
    assert "failed step failed-step (apply_patch): access denied" in receipt
    assert "unfinished step unfinished-step (restart_service)" in receipt
    assert "side effects are unverified" in receipt
    assert "Nested Specialist) status=completed; completed receipt: nested completed receipt" in receipt
    assert "must not leak" not in receipt


def test_failed_delegation_without_evidence_has_no_timeout_claim() -> None:
    """Non-timeout terminal outcomes share the neutral empty-evidence message."""
    assert _bounded_timeout_receipt([]) == "No completed tool evidence was captured."


@pytest.mark.asyncio
async def test_detached_code_mode_scope_resets_after_parallel_failure() -> None:
    """A child-run boundary is local to its tasks and never consumes the parent scope."""
    async def scope() -> object:
        return get_code_mode_tool_result_scope()

    def failing_child() -> None:
        with detached_code_mode_tool_results():
            assert get_code_mode_tool_result_scope() is None
            raise RuntimeError("child failed")

    with unbounded_model_tool_results() as parent_scope:
        parent_scope.outer_tool_call_id = "parent-run-code"
        with detached_code_mode_tool_results():
            child_scopes = await asyncio.gather(scope(), scope())
        assert child_scopes == [None, None]
        assert get_code_mode_tool_result_scope() is parent_scope

        pytest.raises(RuntimeError, failing_child).match("child failed")
        assert get_code_mode_tool_result_scope() is parent_scope


def test_timeout_receipt_has_a_global_evidence_bound_and_omission_marker() -> None:
    executor = AutonomousAgentExecutor(MagicMock())
    executor._pending_steps = [
        {
            "id": f"step-{index}",
            "step_number": index,
            "type": "tool_result",
            "content": {
                "tool_name": "read_status",
                "result": "x" * 10_000,
                "is_error": False,
            },
        }
        for index in range(10)
    ]

    receipt = format_delegation_timeout_receipt("Slow Specialist", executor)

    assert len(receipt) <= 20_000
    assert "[partial evidence truncated;" in receipt


@pytest.fixture(autouse=True)
def mock_runtime_config():
    with patch(
        "src.services.execution.autonomous_agent_executor.get_llm_configs",
        new_callable=AsyncMock,
        return_value=[
            LLMConfig(
                provider="openai",
                model="test-model",
                api_key="test-key",
            )
        ],
    ) as mock_get_config, patch(
        "src.services.execution.autonomous_agent_executor.AIBehaviorService.get_agent_execution_mode",
        new=AsyncMock(return_value="delegated"),
    ):
        yield mock_get_config


@pytest.fixture
def mock_session():
    """Create a mock session factory (async_sessionmaker) for the executor.

    The executor expects a session factory, not a raw session. This fixture
    returns a callable that produces an async context manager yielding a
    mock session.
    """
    session = AsyncMock()
    session.add = MagicMock()
    session.flush = AsyncMock()
    session.commit = AsyncMock()
    session.get = AsyncMock(return_value=None)

    mock_ctx = AsyncMock()
    mock_ctx.__aenter__ = AsyncMock(return_value=session)
    mock_ctx.__aexit__ = AsyncMock(return_value=False)

    factory = MagicMock(return_value=mock_ctx)
    # Attach session for tests that need to inspect it
    factory._mock_session = session
    return factory


@pytest.fixture
def mock_agent():
    agent = MagicMock()
    agent.id = uuid4()
    agent.name = "Test Agent"
    agent.system_prompt = "You are a test agent."
    agent.tools = []
    agent.system_tools = []
    agent.knowledge_sources = []
    agent.delegated_agents = []
    agent.max_iterations = 10
    agent.max_token_budget = 50000
    agent.llm_profile_id = None
    agent.llm_max_tokens = None
    agent.organization_id = uuid4()
    return agent


@pytest.fixture(autouse=True)
def authorized_agent_runtime(mock_agent):
    """Keep loop tests independent of durable caller rehydration.

    Authorization freshness, original-user reach, and live tool bindings are
    covered by test_agent_runtime_authorization's database-backed cases.
    """

    async def authorize(_session, caller, agent_id):
        assert agent_id == mock_agent.id
        return caller, mock_agent

    child_caller = _canonical_caller(
        None, fallback_organization_id=mock_agent.organization_id
    )
    child_caller = Caller(child_caller.principal, MagicMock())

    async def fixed_composition(agent, **kwargs):
        """These legacy lifecycle units isolate the newly shared catalog adapter.

        Real composition and live graph authorization have their own focused
        unit and DB/E2E coverage. Preserve this module's explicit tool scripts.
        """
        async def resolve(name, arguments):
            return SimpleNamespace(
                owner=agent, original_name=name, arguments=arguments,
                workflow_ids=kwargs["entry_workflow_ids"],
            )

        def entry_toolset(execute, event_handler=None, toolset_id="test-entry"):
            return BifrostToolset(
                kwargs["entry_definitions"], execute,
                event_handler=event_handler, toolset_id=toolset_id,
            )

        return SimpleNamespace(
            entry_definitions=kwargs["entry_definitions"], instructions="",
            resolve_call=resolve, provenance_for=lambda *_: {},
            entry_toolset=entry_toolset,
            capabilities=lambda *_: [],
        )

    with (
        patch(
            "src.services.execution.autonomous_agent_executor.build_agent_composition",
            new=AsyncMock(side_effect=fixed_composition),
        ),
        patch(
            "src.services.execution.autonomous_agent_executor.authorize_agent_execution",
            new=AsyncMock(side_effect=authorize),
        ),
        patch(
            "src.services.execution.autonomous_agent_executor.load_runtime_principal",
            new=AsyncMock(return_value=MagicMock()),
        ) as load_child_principal,
        patch(
            "src.services.execution.autonomous_agent_executor.load_caller",
            new=AsyncMock(return_value=child_caller),
        ),
    ):
        yield SimpleNamespace(
            child_caller=child_caller,
            load_child_principal=load_child_principal,
        )


class TestAutonomousAgentExecutor:
    @pytest.mark.asyncio
    async def test_revocation_during_composition_returns_failure_without_model_request(
        self, mock_session, mock_agent, mock_runtime_config,
    ):
        mock_agent.delegated_agents = [SimpleNamespace(id=uuid4())]
        with (
            patch("src.services.execution.autonomous_agent_executor.resolve_agent_tools", new=AsyncMock(return_value=([], {}))),
            patch("src.services.execution.autonomous_agent_executor.build_agent_composition", new=AsyncMock(side_effect=AgentRuntimeAuthorizationError("Agent revoked"))),
            patch("src.services.agent_runtime.model_factory.create_agent_model") as create_model,
        ):
            result = await AutonomousAgentExecutor(mock_session).run(
                agent=mock_agent, input_data={}, caller=_canonical_caller(None),
                run_user_id=None, run_as=None, agent_execution_mode="automatic",
            )
        assert result["status"] == "failed"
        assert result["error"] == "Agent revoked"
        assert result["iterations_used"] == 0
        create_model.assert_not_called()

    @pytest.mark.asyncio
    async def test_knowledge_search_deduplicates_evidence_across_queries(
        self,
        mock_session,
        mock_agent,
    ):
        mock_agent.knowledge_sources = ["halo_kb"]
        embedding_client = MagicMock()
        embedding_client.embed_single = AsyncMock(return_value=[0.1, 0.2])
        document = KnowledgeDocument(
            id="chunk-1",
            content="Configure Technical POC with Contact Types.",
            namespace="halo_kb",
            score=0.9,
            key="contact-types",
            metadata={"title": "Contact Types"},
        )
        repository = MagicMock()
        repository.search = AsyncMock(return_value=[document])
        executor = AutonomousAgentExecutor(mock_session)

        with patch(
            "src.services.embeddings.get_embedding_client",
            new_callable=AsyncMock,
            return_value=embedding_client,
        ), patch(
            "src.repositories.knowledge.KnowledgeRepository",
            return_value=repository,
        ):
            first = json.loads(
                await executor._execute_knowledge_search(
                    ToolCallRequest(
                        id="first",
                        name="search_knowledge",
                        arguments={"query": "technical poc"},
                    ),
                    mock_agent,
                )
            )
            second = json.loads(
                await executor._execute_knowledge_search(
                    ToolCallRequest(
                        id="second",
                        name="search_knowledge",
                        arguments={"query": "billing contact role"},
                    ),
                    mock_agent,
                )
            )

        assert first["count"] == 1
        assert second["count"] == 0
        assert second["omitted_duplicate_evidence"] == 1
        assert repository.search.call_count == 2

    @pytest.mark.asyncio
    @patch("src.services.agent_runtime.model_factory.create_agent_model")
    @patch("src.services.execution.autonomous_agent_executor.resolve_agent_tools")
    async def test_run_returns_structured_result(self, mock_resolve_tools, mock_create_model, mock_session, mock_agent, mock_runtime_config):
        """Run returns output, iterations_used, tokens_used, status."""
        mock_resolve_tools.return_value = ([], {})

        mock_llm = AsyncMock()
        mock_llm.complete = AsyncMock(return_value=LLMResponse(
            content="Hello world",
            tool_calls=None,
            finish_reason="end_turn",
            input_tokens=100,
            output_tokens=50,
        ))
        mock_create_model.return_value = LegacyMockModel(mock_llm)

        executor = AutonomousAgentExecutor(mock_session)
        result = await executor.run(
            agent=mock_agent,
            input_data={"message": "hello"},
            run_id=str(uuid4()),
            caller=_canonical_caller(None, fallback_organization_id=mock_agent.organization_id),
            run_user_id=None,
            run_as=None,
        )

        assert result["status"] == "completed"
        assert result["output"] == "Hello world"
        assert result["iterations_used"] == 1
        assert result["tokens_used"] == 150
        mock_runtime_config.assert_awaited_with(
            mock_session._mock_session,
            profile_id=mock_agent.llm_profile_id,
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("from_workflow", [False, True])
    async def test_run_delegation_persists_chat_child_and_caller(
        self, mock_session, mock_agent, authorized_agent_runtime, from_workflow
    ):
        delegated = MagicMock()
        delegated.id = uuid4()
        delegated.name = "Chat Specialist"
        delegated.description = "Handles chat work"
        delegated.is_active = True
        delegated.system_prompt = "Do specialist work."
        delegated.tools = []
        delegated.system_tools = []
        delegated.knowledge_sources = []
        delegated.delegated_agents = []
        delegated.max_iterations = 5
        delegated.max_token_budget = 1000
        delegated.llm_profile_id = uuid4()
        delegated.llm_max_tokens = 200
        # Global specialists remain valid delegates for an org-scoped parent.
        delegated.organization_id = None
        mock_agent.delegated_agents = [delegated]

        query_result = MagicMock()
        query_result.scalar_one_or_none.return_value = delegated
        mock_session._mock_session.execute = AsyncMock(return_value=query_result)

        created_runs: list[AgentRun] = []

        def capture_add(value):
            if isinstance(value, AgentRun):
                created_runs.append(value)

        mock_session._mock_session.add.side_effect = capture_add

        async def get_created(model, run_id):
            if model is AgentRun and created_runs and created_runs[0].id == run_id:
                return created_runs[0]
            return None

        mock_session._mock_session.get.side_effect = get_created

        conversation_id = uuid4()
        caller = {
            "user_id": str(uuid4()),
            "email": "person@example.com",
            "name": "Person",
        }
        canonical = _canonical_caller(caller)
        source = uuid4() if from_workflow else None
        if from_workflow:
            canonical.principal.runtime_authority = MagicMock(workflow_id=source)
        tool_call = ToolCallRequest(
            id="tc1",
            name="delegate_to_chat_specialist",
            arguments={"task": "Investigate the request"},
        )
        executor = AutonomousAgentExecutor(mock_session)
        shared_usage = RunUsage()
        shared_budget = AgentRunBudget(max_requests=10, max_total_tokens=20_000)
        run_user_id = uuid4()

        with (
            patch.object(
                AutonomousAgentExecutor,
                "run",
                new_callable=AsyncMock,
                return_value={
                    "output": "Investigation complete",
                    "status": "completed",
                    "iterations_used": 2,
                    "tokens_used": 123,
                    "llm_model": "cheap-model",
                },
            ) as mock_child_run,
            patch(
                "src.services.execution.summary_dispatch.stage_summary",
                new_callable=AsyncMock,
                return_value=None,
            ) as mock_stage_summary,
        ):
            outcome = await executor.run_delegation(
                parent_agent=mock_agent,
                tool_call=tool_call,
                conversation_id=conversation_id,
                caller=canonical,
                acting_user_id=UUID(caller["user_id"]),
                _shared_usage=shared_usage,
                _shared_budget=shared_budget,
                run_user_id=run_user_id,
                run_as=None,
            )

        assert outcome.status == "completed"
        assert outcome.output == "Investigation complete"
        assert len(created_runs) == 1
        child_run = created_runs[0]
        assert child_run.permission_workflow_id == source
        assert child_run.trigger_type == "delegation"
        assert child_run.parent_run_id is None
        assert child_run.conversation_id == conversation_id
        assert child_run.caller_user_id == caller["user_id"]
        assert child_run.caller_email == caller["email"]
        assert child_run.caller_name == caller["name"]
        # A delegated run keeps the delegating run's user.
        assert child_run.run_user_id == run_user_id
        assert child_run.acting_user_id == UUID(caller["user_id"])
        assert child_run.status == "completed"
        assert child_run.completed_at is not None
        mock_stage_summary.assert_awaited_once()
        assert mock_stage_summary.await_args.args[1] == child_run.id
        mock_child_run.assert_awaited_once_with(
            agent=delegated,
            input_data={
                "task": "Investigate the request",
                "_delegated_from": mock_agent.name,
            },
            run_id=str(child_run.id),
            caller=authorized_agent_runtime.child_caller,
            _shared_usage=shared_usage,
            _shared_budget=shared_budget,
            run_user_id=run_user_id,
            run_as=None,
            acting=None,
            agent_execution_mode="delegated",
        )
        child_payload = authorized_agent_runtime.load_child_principal.await_args.args[1]
        assert child_payload == {
            "credential_kind": "agent_run",
            "sub": str(child_run.id),
        }

    @pytest.mark.asyncio
    async def test_bound_workflow_launch_keeps_canonical_caller_separate_from_actor(
        self, mock_session, mock_agent
    ):
        workflow_id = uuid4()
        original_user_id = uuid4()
        actor_id = uuid4()
        organization_id = uuid4()
        executor = AutonomousAgentExecutor(mock_session)
        executor._tool_workflow_id_map = {"specialist_tool": workflow_id}
        caller = _canonical_caller(
            {
                "user_id": str(original_user_id),
                "email": "original@contoso.example",
                "organization_id": str(organization_id),
            }
        )
        executor._caller = caller
        executor._acting = ActingUser(
            user_id=str(actor_id), email="actor@contoso.example", name="Actor",
            organization_id=organization_id, is_platform_admin=False,
            is_external=False, is_provider_org=False,
        )

        with patch(
            "src.services.execution.autonomous_agent_executor.execute_agent_workflow_tool",
            new_callable=AsyncMock,
            return_value=MagicMock(
                execution_id=str(uuid4()), status=ExecutionStatus.SUCCESS, result={"ok": True}
            ),
        ) as launch:
            result = await executor._execute_tool(
                ToolCallRequest(id="tc1", name="specialist_tool", arguments={"value": 1}),
                mock_agent,
            )

        assert result == '{"ok": true}'
        launch.assert_awaited_once_with(
            agent_id=mock_agent.id, workflow_id=workflow_id, parameters={"value": 1},
            caller=caller, artifact_workspace_id=None,
        )


    @pytest.mark.asyncio
    async def test_workflow_tool_refuses_missing_canonical_caller(self, mock_session, mock_agent):
        executor = AutonomousAgentExecutor(mock_session)
        executor._tool_workflow_id_map = {"scheduled_tool": uuid4()}

        with pytest.raises(ToolError, match="caller is unavailable"):
            await executor._execute_tool(
                ToolCallRequest(id="tc1", name="scheduled_tool", arguments={}), mock_agent
            )


    def test_global_caller_scope_does_not_fall_back_to_agent_org(
        self, mock_session, mock_agent
    ):
        caller_user_id = uuid4()
        acting = _acting_from_test_data(
            caller_user_id,
            {"user_id": str(caller_user_id), "organization_id": None},
            mock_agent,
        )

        assert acting.organization_id is None

    def test_caller_claims_use_canonical_superuser_key_and_keep_scope_flags(
        self, mock_session, mock_agent
    ):
        caller_user_id = uuid4()

        acting = _acting_from_test_data(
            caller_user_id,
            {
                "user_id": str(caller_user_id),
                "organization_id": str(uuid4()),
                "is_superuser": True,
                "is_external": True,
                "is_provider_org": True,
            },
            mock_agent,
        )

        assert (acting.is_platform_admin, acting.is_external, acting.is_provider_org) == (True, True, True)

    def test_run_without_caller_uses_agent_org(self, mock_session, mock_agent):
        acting = _acting_from_test_data(None, None, mock_agent)

        assert acting.organization_id == mock_agent.organization_id

    @pytest.mark.asyncio
    async def test_system_tool_uses_canonical_caller_and_current_agent_namespaces(
        self,
        mock_session,
        mock_agent,
    ):
        caller_user_id = uuid4()
        caller_org_id = uuid4()
        captured_context = None

        async def system_tool(context, **_arguments):
            nonlocal captured_context
            captured_context = context
            from mcp.types import ImageContent
            from src.services.mcp_server.tool_result import ToolResult

            return ToolResult(
                content=[ImageContent(type="image", data="aGVsbG8=", mime_type="image/png")],
                structured_content={"ok": True},
            )

        mock_agent.knowledge_sources = ["current-agent-kb"]
        executor = AutonomousAgentExecutor(mock_session)
        executor._caller = _canonical_caller(
            {
                "user_id": str(caller_user_id),
                "email": "person@example.com",
                "name": "Person",
                "organization_id": str(caller_org_id),
                "is_superuser": True,
            }
        )

        with patch(
            "src.services.mcp_server.server.get_system_tool_function",
            return_value=system_tool,
        ):
            result = await executor._execute_system_tool(
                ToolCallRequest(
                    id="tc1",
                    name="specialist_system_tool",
                    arguments={},
                ),
                mock_agent,
            )

        assert captured_context is not None
        assert captured_context.user_id == caller_user_id
        assert captured_context.user_email == "person@example.com"
        assert captured_context.user_name == "Person"
        assert captured_context.org_id == caller_org_id
        assert captured_context.is_platform_admin is True
        assert captured_context.is_external is False
        assert captured_context.is_provider_org is False
        assert captured_context.accessible_namespaces == ["current-agent-kb"]
        assert captured_context.session is mock_session._mock_session

        payload = json.loads(result)
        assert payload["structured_content"] == {"ok": True}
        assert payload["content"][0]["mimeType"] == "image/png"

    @pytest.mark.asyncio
    async def test_system_tool_refuses_missing_canonical_caller(
        self,
        mock_session,
        mock_agent,
    ):
        executor = AutonomousAgentExecutor(mock_session)
        with pytest.raises(ToolError, match="caller is unavailable"):
            await executor._execute_system_tool(
                ToolCallRequest(id="tc1", name="specialist_system_tool", arguments={}),
                mock_agent,
            )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("child_result", "expected_status", "expected_error"),
        [
            (
                {
                    "output": None,
                    "status": "failed",
                    "error": "Provider unavailable",
                },
                "failed",
                "Provider unavailable",
            ),
            (
                {
                    "output": None,
                    "status": "cancelled",
                },
                "cancelled",
                "was cancelled",
            ),
            (
                {
                    "output": None,
                    "status": "paused",
                    "message": "Specialist is paused",
                },
                "paused",
                "Specialist is paused",
            ),
            (
                {
                    "output": None,
                    "status": "budget_exceeded",
                },
                "budget_exceeded",
                "exceeded its budget",
            ),
        ],
    )
    async def test_run_delegation_terminalizes_non_success_statuses(
        self,
        mock_session,
        mock_agent,
        child_result,
        expected_status,
        expected_error,
    ):
        delegated = MagicMock()
        delegated.id = uuid4()
        delegated.name = "Lifecycle Specialist"
        delegated.is_active = True
        delegated.tools = []
        delegated.delegated_agents = []
        delegated.max_iterations = 5
        delegated.max_token_budget = 1000
        delegated.organization_id = mock_agent.organization_id
        mock_agent.delegated_agents = [delegated]

        query_result = MagicMock()
        query_result.scalar_one_or_none.return_value = delegated
        mock_session._mock_session.execute = AsyncMock(return_value=query_result)

        created_runs: list[AgentRun] = []
        mock_session._mock_session.add.side_effect = (
            lambda value: created_runs.append(value)
            if isinstance(value, AgentRun)
            else None
        )
        mock_session._mock_session.get.side_effect = (
            lambda model, _run_id: created_runs[0]
            if model is AgentRun and created_runs
            else None
        )

        executor = AutonomousAgentExecutor(mock_session)
        caller = _canonical_caller(
            None, fallback_organization_id=mock_agent.organization_id
        )
        tool_call = ToolCallRequest(
            id="tc1",
            name="delegate_to_lifecycle_specialist",
            arguments={"task": "Exercise lifecycle"},
        )

        with patch.object(
            AutonomousAgentExecutor,
            "run",
            new_callable=AsyncMock,
            return_value={
                **child_result,
                "iterations_used": 1,
                "tokens_used": 10,
                "llm_model": "cheap-model",
            },
        ):
            outcome = await executor.run_delegation(
                parent_agent=mock_agent,
                tool_call=tool_call,
                parent_run_id=str(uuid4()),
                caller=caller,
                acting_user_id=caller.principal.user_id,
                run_user_id=None,
                run_as=None,
            )

        assert outcome.status == expected_status
        assert expected_error in (outcome.error or "")
        assert created_runs[0].status == expected_status
        assert expected_error in (created_runs[0].error or "")
        assert created_runs[0].completed_at is not None

    @pytest.mark.asyncio
    async def test_run_delegation_terminalizes_unexpected_exception(
        self, mock_session, mock_agent
    ):
        delegated = MagicMock()
        delegated.id = uuid4()
        delegated.name = "Crasher"
        delegated.is_active = True
        delegated.tools = []
        delegated.delegated_agents = []
        delegated.max_iterations = 5
        delegated.max_token_budget = 1000
        delegated.organization_id = mock_agent.organization_id
        mock_agent.delegated_agents = [delegated]

        query_result = MagicMock()
        query_result.scalar_one_or_none.return_value = delegated
        mock_session._mock_session.execute = AsyncMock(return_value=query_result)
        created_runs: list[AgentRun] = []
        mock_session._mock_session.add.side_effect = (
            lambda value: created_runs.append(value)
            if isinstance(value, AgentRun)
            else None
        )
        mock_session._mock_session.get.side_effect = (
            lambda model, _run_id: created_runs[0]
            if model is AgentRun and created_runs
            else None
        )

        executor = AutonomousAgentExecutor(mock_session)
        caller = _canonical_caller(
            None, fallback_organization_id=mock_agent.organization_id
        )
        with patch.object(
            AutonomousAgentExecutor,
            "run",
            new_callable=AsyncMock,
            side_effect=RuntimeError("Connection lost"),
        ):
            outcome = await executor.run_delegation(
                parent_agent=mock_agent,
                tool_call=ToolCallRequest(
                    id="tc1",
                    name="delegate_to_crasher",
                    arguments={"task": "Crash"},
                ),
                parent_run_id=str(uuid4()),
                caller=caller,
                acting_user_id=caller.principal.user_id,
                run_user_id=None,
                run_as=None,
            )

        assert outcome.status == "failed"
        assert outcome.error == "Connection lost"
        assert created_runs[0].status == "failed"
        assert created_runs[0].error == "Connection lost"
        assert created_runs[0].completed_at is not None

    @pytest.mark.asyncio
    async def test_run_delegation_keeps_completed_evidence_when_wait_for_times_out(
        self, mock_session, mock_agent
    ):
        """The deadline retains completed facts and marks unfinished work unverified."""
        delegated = MagicMock()
        delegated.id = uuid4()
        delegated.name = "Slow Specialist"
        delegated.is_active = True
        delegated.tools = []
        delegated.delegated_agents = []
        delegated.max_iterations = 5
        delegated.max_token_budget = 1000
        delegated.organization_id = mock_agent.organization_id
        mock_agent.delegated_agents = [delegated]

        query_result = MagicMock()
        query_result.scalar_one_or_none.return_value = delegated
        mock_session._mock_session.execute = AsyncMock(return_value=query_result)
        created_runs: list[AgentRun] = []
        mock_session._mock_session.add.side_effect = (
            lambda value: created_runs.append(value)
            if isinstance(value, AgentRun)
            else None
        )
        mock_session._mock_session.get.side_effect = (
            lambda model, _run_id: created_runs[0]
            if model is AgentRun and created_runs
            else None
        )

        completed_step_id = str(uuid4())
        unfinished_step_id = str(uuid4())

        async def child_run_until_deadline(child_executor, **_kwargs):
            # Two model responses land before the delegation deadline.
            child_executor._own_tokens = 1_200 + 800
            child_executor._current_run_id = _kwargs["run_id"]
            child_executor._pending_steps = [
                {
                    "id": completed_step_id,
                    "run_id": _kwargs["run_id"],
                    "step_number": 1,
                    "type": "tool_result",
                    "content": {
                        "tool_name": "inspect_device",
                        "result": "device reachable",
                        "is_error": False,
                    },
                },
                {
                    "id": unfinished_step_id,
                    "run_id": _kwargs["run_id"],
                    "step_number": 2,
                    "type": "tool_call",
                    "content": {
                        "tool_name": "restart_device",
                        "arguments": {"device": "must not leak"},
                    },
                },
            ]
            await asyncio.Event().wait()

        executor = AutonomousAgentExecutor(mock_session)
        caller = _canonical_caller(
            None, fallback_organization_id=mock_agent.organization_id
        )
        original_wait_for = asyncio.wait_for

        async def shortened_deadline(coro, timeout):
            if timeout == DELEGATION_TIMEOUT_SECONDS:
                return await original_wait_for(coro, timeout=0.01)
            return await original_wait_for(coro, timeout=timeout)

        with patch.object(
            AutonomousAgentExecutor,
            "run",
            autospec=True,
            side_effect=child_run_until_deadline,
        ), patch(
            "src.services.execution.autonomous_agent_executor.asyncio.wait_for",
            new=shortened_deadline,
        ):
            outcome = await executor.run_delegation(
                parent_agent=mock_agent,
                tool_call=ToolCallRequest(
                    id="tc1",
                    name="delegate_to_slow_specialist",
                    arguments={"task": "Take too long"},
                ),
                parent_run_id=str(uuid4()),
                caller=caller,
                acting_user_id=caller.principal.user_id,
                run_user_id=None,
                run_as=None,
            )

        assert outcome.status == "timeout"
        assert f"completed step {completed_step_id} (inspect_device)" in (outcome.error or "")
        assert f"unfinished step {unfinished_step_id} (restart_device)" in (outcome.error or "")
        assert "must not leak" not in (outcome.error or "")
        assert created_runs[0].tokens_used == 2_000
        assert created_runs[0].output["text"] == outcome.output
        assert "device reachable" in created_runs[0].output["text"]
        assert created_runs[0].error == "Delegation to Slow Specialist timed out after 600s"
        assert executor.subtree_tokens == 2_000

    @pytest.mark.asyncio
    @patch("src.services.agent_runtime.model_factory.create_agent_model")
    @patch("src.services.execution.autonomous_agent_executor.resolve_agent_tools")
    async def test_run_excludes_concurrent_sibling_usage_on_shared_ledger(
        self, mock_resolve_tools, mock_create_model, mock_session, mock_agent
    ):
        """A delegate's total is its own calls, not whatever siblings charged meanwhile."""
        mock_agent.system_tools = ["system_tool"]
        mock_resolve_tools.return_value = ([_tool("system_tool")], {})
        mock_llm = AsyncMock()
        mock_llm.complete = AsyncMock(side_effect=[
            LLMResponse(
                content=None,
                tool_calls=[ToolCallRequest(id="tc1", name="system_tool", arguments={})],
                finish_reason="tool_use",
                input_tokens=100,
                output_tokens=50,
            ),
            LLMResponse(
                content="Final answer",
                tool_calls=None,
                finish_reason="end_turn",
                input_tokens=200,
                output_tokens=100,
            ),
        ])
        mock_create_model.return_value = LegacyMockModel(mock_llm)
        shared_usage = RunUsage(input_tokens=1_000)

        async def sibling_charges_ledger(*_args, **_kwargs):
            # A concurrent sibling delegate records usage mid-run.
            shared_usage.input_tokens += 7_000
            return "system output"

        executor = AutonomousAgentExecutor(mock_session)
        executor._execute_system_tool = AsyncMock(side_effect=sibling_charges_ledger)
        result = await executor.run(
            agent=mock_agent,
            input_data={"task": "do something"},
            run_id=str(uuid4()),
            caller=_canonical_caller(None, fallback_organization_id=mock_agent.organization_id),
            _shared_usage=shared_usage,
            _shared_budget=AgentRunBudget(max_requests=10, max_total_tokens=50_000),
            run_user_id=None,
            run_as=None,
        )

        assert result["status"] == "completed"
        assert result["tokens_used"] == 450
        assert shared_usage.total_tokens == 1_000 + 7_000 + 450

    @pytest.mark.asyncio
    async def test_run_delegation_rejects_cross_org_target(
        self, mock_session, mock_agent
    ):
        delegated = MagicMock()
        delegated.id = uuid4()
        delegated.name = "Other Org Specialist"
        delegated.is_active = True
        delegated.organization_id = uuid4()
        mock_agent.delegated_agents = [delegated]

        executor = AutonomousAgentExecutor(mock_session)
        caller = _canonical_caller(
            None, fallback_organization_id=mock_agent.organization_id
        )
        with pytest.raises(ToolError, match="outside the parent agent's organization"):
            await executor.run_delegation(
                parent_agent=mock_agent,
                tool_call=ToolCallRequest(
                    id="tc1",
                    name="delegate_to_other_org_specialist",
                    arguments={"task": "Cross a boundary"},
                ),
                parent_run_id=str(uuid4()),
                caller=caller,
                acting_user_id=caller.principal.user_id,
                run_user_id=None,
                run_as=None,
            )

        mock_session._mock_session.add.assert_not_called()

    @pytest.mark.asyncio
    async def test_run_delegation_revalidates_current_link_and_scope(
        self,
        mock_session,
        mock_agent,
    ):
        delegated = MagicMock()
        delegated.id = uuid4()
        delegated.name = "Former Specialist"
        delegated.is_active = True
        delegated.organization_id = mock_agent.organization_id
        mock_agent.delegated_agents = [delegated]

        query_result = MagicMock()
        query_result.scalar_one_or_none.return_value = None
        mock_session._mock_session.execute = AsyncMock(return_value=query_result)

        executor = AutonomousAgentExecutor(mock_session)
        caller = _canonical_caller(
            None, fallback_organization_id=mock_agent.organization_id
        )
        with pytest.raises(
            ToolError,
            match="no longer active, authorized, or in scope",
        ):
            await executor.run_delegation(
                parent_agent=mock_agent,
                tool_call=ToolCallRequest(
                    id="tc1",
                    name="delegate_to_former_specialist",
                    arguments={"task": "Use a stale parent relationship"},
                ),
                parent_run_id=str(uuid4()),
                caller=caller,
                acting_user_id=caller.principal.user_id,
                run_user_id=None,
                run_as=None,
            )

        statement = mock_session._mock_session.execute.await_args.args[0]
        compiled = str(statement)
        assert "JOIN agent_delegations" in compiled
        assert "agent_delegations.parent_agent_id" in compiled
        assert "FOR UPDATE" in compiled
        mock_session._mock_session.add.assert_not_called()

    @pytest.mark.asyncio
    async def test_run_delegation_terminalizes_then_reraises_parent_cancellation(
        self, mock_session, mock_agent
    ):
        delegated = MagicMock()
        delegated.id = uuid4()
        delegated.name = "Cancelled Specialist"
        delegated.is_active = True
        delegated.tools = []
        delegated.delegated_agents = []
        delegated.max_iterations = 5
        delegated.max_token_budget = 1000
        delegated.organization_id = mock_agent.organization_id
        mock_agent.delegated_agents = [delegated]

        query_result = MagicMock()
        query_result.scalar_one_or_none.return_value = delegated
        mock_session._mock_session.execute = AsyncMock(return_value=query_result)
        created_runs: list[AgentRun] = []
        mock_session._mock_session.add.side_effect = (
            lambda value: created_runs.append(value)
            if isinstance(value, AgentRun)
            else None
        )
        mock_session._mock_session.get.side_effect = (
            lambda model, _run_id: created_runs[0]
            if model is AgentRun and created_runs
            else None
        )

        nested_child_run_id = uuid4()

        async def cancel_after_nested_child_finalizes(child_executor, **_kwargs):
            child_executor._finalized_delegation_outcomes.append(
                DelegationOutcome(
                    child_run_id=nested_child_run_id,
                    agent_name="Nested Specialist",
                    status="cancelled",
                    output=None,
                    error="Delegation to Nested Specialist was cancelled",
                    duration_ms=5,
                    evidence="completed step nested-tool-step (read_device): reachable",
                )
            )
            raise asyncio.CancelledError()

        executor = AutonomousAgentExecutor(mock_session)
        caller = _canonical_caller(
            None, fallback_organization_id=mock_agent.organization_id
        )
        with patch.object(
            AutonomousAgentExecutor,
            "run",
            autospec=True,
            side_effect=cancel_after_nested_child_finalizes,
        ), pytest.raises(asyncio.CancelledError):
            await executor.run_delegation(
                parent_agent=mock_agent,
                tool_call=ToolCallRequest(
                    id="tc1",
                    name="delegate_to_cancelled_specialist",
                    arguments={"task": "Wait"},
                ),
                parent_run_id=str(uuid4()),
                caller=caller,
                acting_user_id=caller.principal.user_id,
                run_user_id=None,
                run_as=None,
            )

        assert created_runs[0].status == "cancelled"
        assert created_runs[0].completed_at is not None
        assert executor._finalized_delegation_outcomes[0].status == "cancelled"
        assert "completed step nested-tool-step" in (
            executor._finalized_delegation_outcomes[0].evidence or ""
        )
        outer_timeout_receipt = format_delegation_timeout_receipt(
            "Outer Specialist", executor
        )
        assert "status=cancelled" in outer_timeout_receipt
        assert "completed step nested-tool-step (read_device): reachable" in (
            outer_timeout_receipt
        )

    @pytest.mark.asyncio
    async def test_child_checks_ancestor_cancel_flags(self, mock_session):
        child_run_id = str(uuid4())
        root_run_id = str(uuid4())
        redis = AsyncMock()
        redis.get = AsyncMock(side_effect=[None, b"1"])
        executor = AutonomousAgentExecutor(
            mock_session,
            redis_client=redis,
            _ancestor_run_ids=(root_run_id,),
        )

        assert await executor._check_cancelled(child_run_id) is True
        assert redis.get.await_args_list == [
            ((f"bifrost:agent_run:{child_run_id}:cancel",),),
            ((f"bifrost:agent_run:{root_run_id}:cancel",),),
        ]

    @pytest.mark.asyncio
    async def test_autonomous_delegation_raises_tool_error_for_failed_child(
        self, mock_session, mock_agent
    ):
        executor = AutonomousAgentExecutor(mock_session)
        executor._current_run_id = str(uuid4())
        executor._caller = _canonical_caller(
            None, fallback_organization_id=mock_agent.organization_id
        )
        executor._acting_user_id = executor._caller.principal.user_id
        failed = DelegationOutcome(
            child_run_id=uuid4(),
            agent_name="Broken Specialist",
            status="failed",
            output=None,
            error="Provider unavailable",
            duration_ms=12,
        )
        executor.run_delegation = AsyncMock(return_value=failed)

        with pytest.raises(ToolError, match="Provider unavailable"):
            await executor._execute_delegation(
                ToolCallRequest(
                    id="tc1",
                    name="delegate_to_broken_specialist",
                    arguments={"task": "Do work"},
                ),
                mock_agent,
            )

    @pytest.mark.asyncio
    async def test_autonomous_delegation_exposes_timeout_receipt_as_tool_error(
        self, mock_session, mock_agent
    ):
        executor = AutonomousAgentExecutor(mock_session)
        executor._current_run_id = str(uuid4())
        executor._caller = _canonical_caller(
            None, fallback_organization_id=mock_agent.organization_id
        )
        executor._acting_user_id = executor._caller.principal.user_id
        receipt = (
            "Delegation to Slow Specialist timed out after 600s\n"
            "completed step evidence-step (read_device): reachable"
        )
        executor.run_delegation = AsyncMock(
            return_value=DelegationOutcome(
                child_run_id=uuid4(),
                agent_name="Slow Specialist",
                status="timeout",
                output=receipt,
                error=receipt,
                duration_ms=600_000,
            )
        )

        with pytest.raises(ToolError, match="completed step evidence-step"):
            await executor._execute_delegation(
                ToolCallRequest(
                    id="tc1",
                    name="delegate_to_slow_specialist",
                    arguments={"task": "Do work"},
                ),
                mock_agent,
            )

    @pytest.mark.asyncio
    async def test_autonomous_delegation_refuses_missing_acting_user(
        self, mock_session, mock_agent
    ):
        executor = AutonomousAgentExecutor(mock_session)
        executor._caller = _canonical_caller(
            None, fallback_organization_id=mock_agent.organization_id
        )
        executor.run_delegation = AsyncMock()

        with pytest.raises(ToolError, match="acting user is unavailable"):
            await executor._execute_delegation(
                ToolCallRequest(
                    id="tc1",
                    name="delegate_to_missing_actor",
                    arguments={"task": "Do work"},
                ),
                mock_agent,
            )

        executor.run_delegation.assert_not_awaited()

    @pytest.mark.asyncio
    @patch("src.services.agent_runtime.model_factory.create_agent_model")
    @patch("src.services.execution.autonomous_agent_executor.resolve_agent_tools")
    async def test_run_records_steps(self, mock_resolve_tools, mock_create_model, mock_session, mock_agent):
        """Run records AgentRunStep entries via session.add."""
        mock_resolve_tools.return_value = ([], {})

        mock_llm = AsyncMock()
        mock_llm.complete = AsyncMock(return_value=LLMResponse(
            content="Response",
            tool_calls=None,
            finish_reason="end_turn",
            input_tokens=100,
            output_tokens=50,
        ))
        mock_create_model.return_value = LegacyMockModel(mock_llm)

        executor = AutonomousAgentExecutor(mock_session)
        await executor.run(
            agent=mock_agent,
            input_data={"task": "analyze"},
            run_id=str(uuid4()),
            caller=_canonical_caller(None, fallback_organization_id=mock_agent.organization_id),
            run_user_id=None,
            run_as=None,
        )

        # Verify steps were buffered (Redis-first: steps are in _pending_steps, not DB)
        assert len(executor._pending_steps) >= 2  # llm_request + llm_response
        step_types = [s["type"] for s in executor._pending_steps]
        assert "llm_request" in step_types
        assert "llm_response" in step_types

    @pytest.mark.asyncio
    @patch("src.services.agent_runtime.model_factory.create_agent_model")
    @patch("src.services.execution.autonomous_agent_executor.resolve_agent_tools")
    async def test_run_with_tool_calls(self, mock_resolve_tools, mock_create_model, mock_session, mock_agent):
        """Run executes tools and continues the loop until no more tool calls."""
        workflow_id = uuid4()
        workflow_execution_id = str(uuid4())
        mock_agent.system_tools = ["system_tool"]
        mock_resolve_tools.return_value = (
            [_tool("my_tool"), _tool("system_tool")],
            {"my_tool": workflow_id},
        )

        # First call returns a tool call, second call returns final content
        mock_llm = AsyncMock()
        mock_llm.complete = AsyncMock(side_effect=[
            LLMResponse(
                content=None,
                tool_calls=[
                    ToolCallRequest(id="tc1", name="my_tool", arguments={"x": 1}),
                    ToolCallRequest(id="tc2", name="system_tool", arguments={}),
                ],
                finish_reason="tool_use",
                input_tokens=100,
                output_tokens=50,
            ),
            LLMResponse(
                content="Final answer",
                tool_calls=None,
                finish_reason="end_turn",
                input_tokens=200,
                output_tokens=100,
            ),
        ])
        mock_create_model.return_value = LegacyMockModel(mock_llm)

        # Mock the workflow tool execution (imported inside _execute_tool)
        with patch("src.services.execution.autonomous_agent_executor.execute_agent_workflow_tool") as mock_exec_tool:
            mock_exec_tool.return_value = WorkflowExecutionResponse(
                execution_id=workflow_execution_id,
                status=ExecutionStatus.SUCCESS,
                result="tool output",
            )

            executor = AutonomousAgentExecutor(mock_session)
            executor._execute_system_tool = AsyncMock(return_value="system output")
            result = await executor.run(
                agent=mock_agent,
                input_data={"task": "do something"},
                run_id=str(uuid4()),
                caller=_canonical_caller(None, fallback_organization_id=mock_agent.organization_id),
                run_user_id=None,
                run_as=None,
            )

        assert result["status"] == "completed"
        assert result["output"] == "Final answer"
        assert result["iterations_used"] == 2
        assert result["tokens_used"] == 450  # 150 + 300
        tool_result_steps = {
            step["content"]["tool_name"]: step["content"]
            for step in executor._pending_steps
            if step["type"] == "tool_result"
        }
        assert tool_result_steps["my_tool"]["execution_id"] == workflow_execution_id
        assert tool_result_steps["my_tool"]["is_error"] is False
        assert "execution_id" not in tool_result_steps["system_tool"]
        assert tool_result_steps["system_tool"]["is_error"] is False
        invocation_steps = [
            step
            for step in executor._pending_steps
            if step["type"] in {"tool_call", "tool_result"}
        ]
        assert invocation_steps and all(step["invocation_id"] is not None for step in invocation_steps)
        assert {invocation.audit["tool_name"] for invocation in executor._pending_invocations} == {
            "my_tool",
            "system_tool",
        }
        assert all("result_step" in invocation.audit for invocation in executor._pending_invocations)

    @pytest.mark.asyncio
    @patch("src.services.agent_runtime.model_factory.create_agent_model")
    @patch("src.services.execution.autonomous_agent_executor.resolve_agent_tools")
    async def test_delegated_run_does_not_inherit_parent_code_mode_call(
        self, mock_resolve_tools, mock_create_model, mock_session, mock_agent
    ):
        """A child run owns native tool lifecycles, not its parent's ``run_code`` call."""
        workflow_id = uuid4()
        mock_resolve_tools.return_value = ([_tool("child_tool")], {"child_tool": workflow_id})
        mock_create_model.return_value = _calls_one_tool("child_tool")

        executor = AutonomousAgentExecutor(mock_session, _delegation_depth=1)
        with (
            patch(
                "src.services.execution.autonomous_agent_executor.execute_agent_workflow_tool",
                new_callable=AsyncMock,
                return_value=WorkflowExecutionResponse(
                    execution_id=str(uuid4()),
                    status=ExecutionStatus.SUCCESS,
                    result="child result",
                ),
            ),
            unbounded_model_tool_results() as parent_scope,
        ):
            parent_scope.outer_tool_call_id = "parent-run-code"
            result = await executor.run(
                agent=mock_agent,
                run_id=str(uuid4()),
                caller=_canonical_caller(
                    None, fallback_organization_id=mock_agent.organization_id
                ),
                run_user_id=None,
                run_as=None,
            )
            assert get_code_mode_tool_result_scope() is parent_scope

        assert result["status"] == "completed"
        [invocation] = executor._pending_invocations
        assert invocation.audit["tool_name"] == "child_tool"
        assert invocation.parent_id is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "workflow_status",
        [
            ExecutionStatus.FAILED,
            ExecutionStatus.TIMEOUT,
            ExecutionStatus.CANCELLED,
            ExecutionStatus.COMPLETED_WITH_ERRORS,
        ],
    )
    @patch("src.services.agent_runtime.model_factory.create_agent_model")
    @patch("src.services.execution.autonomous_agent_executor.resolve_agent_tools")
    async def test_run_marks_terminal_workflow_failures_as_errored_results(
        self,
        mock_resolve_tools,
        mock_create_model,
        mock_session,
        mock_agent,
        workflow_status,
    ):
        """Terminal non-success workflow responses retain their ID and record an error."""
        workflow_execution_id = str(uuid4())
        mock_resolve_tools.return_value = (
            [_tool("my_tool")],
            {"my_tool": uuid4()},
        )

        mock_llm = AsyncMock()
        mock_llm.complete = AsyncMock(
            side_effect=[
                LLMResponse(
                    content=None,
                    tool_calls=[
                        ToolCallRequest(
                            id="tc1",
                            name="my_tool",
                            arguments={},
                        )
                    ],
                    finish_reason="tool_use",
                    input_tokens=10,
                    output_tokens=5,
                ),
                LLMResponse(
                    content="Handled failure",
                    tool_calls=None,
                    finish_reason="end_turn",
                    input_tokens=10,
                    output_tokens=5,
                ),
            ]
        )
        mock_create_model.return_value = LegacyMockModel(mock_llm)

        with patch("src.services.execution.autonomous_agent_executor.execute_agent_workflow_tool") as mock_exec_tool:
            mock_exec_tool.return_value = WorkflowExecutionResponse(
                execution_id=workflow_execution_id,
                status=workflow_status,
                error=f"Workflow ended with {workflow_status.value}",
            )

            executor = AutonomousAgentExecutor(mock_session)
            await executor.run(agent=mock_agent, run_id=str(uuid4()), caller=_canonical_caller(None, fallback_organization_id=mock_agent.organization_id), run_user_id=None, run_as=None)

        tool_result = next(
            step["content"]
            for step in executor._pending_steps
            if step["type"] == "tool_result"
        )
        assert tool_result["execution_id"] == workflow_execution_id
        assert tool_result["is_error"] is True
        assert tool_result["result"].startswith("Error:")

    @pytest.mark.asyncio
    @patch("src.services.agent_runtime.model_factory.create_agent_model")
    @patch("src.services.execution.autonomous_agent_executor.resolve_agent_tools")
    async def test_run_reserves_final_iteration_for_handoff(self, mock_resolve_tools, mock_create_model, mock_session, mock_agent):
        """The final allowed request completes without executing another tool."""
        mock_agent.max_iterations = 2
        mock_resolve_tools.return_value = (
            [_tool("my_tool")],
            {"my_tool": uuid4()},
        )

        # Always return tool calls so the loop never ends naturally
        mock_llm = AsyncMock()
        mock_llm.complete = AsyncMock(return_value=LLMResponse(
            content=None,
            tool_calls=[ToolCallRequest(id="tc1", name="my_tool", arguments={})],
            finish_reason="tool_use",
            input_tokens=10,
            output_tokens=5,
        ))
        mock_create_model.return_value = LegacyMockModel(mock_llm)

        with patch("src.services.execution.autonomous_agent_executor.execute_agent_workflow_tool") as mock_exec_tool:
            mock_exec_tool.return_value = MagicMock(result="ok", status=MagicMock(value="completed"))

            executor = AutonomousAgentExecutor(mock_session)
            result = await executor.run(
                agent=mock_agent,
                run_id=str(uuid4()),
                caller=_canonical_caller(None, fallback_organization_id=mock_agent.organization_id),
                run_user_id=None,
                run_as=None,
            )

        assert result["status"] == "completed"
        assert result["iterations_used"] == 2
        assert "configured run budget" in str(result["output"])
        assert mock_exec_tool.await_count == 1

    @pytest.mark.asyncio
    @patch("src.services.agent_runtime.model_factory.create_agent_model")
    @patch("src.services.execution.autonomous_agent_executor.resolve_agent_tools")
    async def test_run_handles_llm_error(self, mock_resolve_tools, mock_create_model, mock_session, mock_agent):
        """Run returns failed status when LLM call raises."""
        mock_resolve_tools.return_value = ([], {})

        mock_llm = AsyncMock()
        mock_llm.complete = AsyncMock(side_effect=RuntimeError("API timeout"))
        mock_create_model.return_value = LegacyMockModel(mock_llm)

        executor = AutonomousAgentExecutor(mock_session)
        result = await executor.run(
            agent=mock_agent,
            run_id=str(uuid4()),
            caller=_canonical_caller(None, fallback_organization_id=mock_agent.organization_id),
            run_user_id=None,
            run_as=None,
        )

        assert result["status"] == "failed"
        assert "API timeout" in result["error"]
        assert result["output"] is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "content",
        ['{"result": 42}', '```json\n{"result": 42}\n```'],
        ids=["bare", "fenced"],
    )
    @patch("src.services.agent_runtime.model_factory.create_agent_model")
    @patch("src.services.execution.autonomous_agent_executor.resolve_agent_tools")
    async def test_run_parses_json_output_when_schema_given(
        self, mock_resolve_tools, mock_create_model, content, mock_session, mock_agent
    ):
        """When output_schema is provided, run parses the JSON reply, fenced or not."""
        mock_resolve_tools.return_value = ([], {})

        mock_llm = AsyncMock()
        mock_llm.complete = AsyncMock(return_value=LLMResponse(
            content=content,
            tool_calls=None,
            finish_reason="end_turn",
            input_tokens=100,
            output_tokens=50,
        ))
        mock_create_model.return_value = LegacyMockModel(mock_llm)

        executor = AutonomousAgentExecutor(mock_session)
        result = await executor.run(
            agent=mock_agent,
            output_schema={"type": "object", "properties": {"result": {"type": "integer"}}},
            run_id=str(uuid4()),
            caller=_canonical_caller(None, fallback_organization_id=mock_agent.organization_id),
            run_user_id=None,
            run_as=None,
        )

        assert result["status"] == "completed"
        assert result["output"] == {"result": 42}

    @pytest.mark.parametrize(
        "content",
        [
            '{"result": 42}',
            '```json\n{"result": 42}\n```',
            '```\n{"result": 42}\n```',
            '  ```json\n{"result": 42}\n```\n',
        ],
    )
    def test_parse_structured_output_accepts_fenced_json(self, content):
        """A ```json fence around the reply must not defeat the structured parse."""
        assert _parse_structured_output(content) == {"result": 42}

    @pytest.mark.parametrize(
        "content",
        ["Not JSON at all", "Here you go:\n```json\n{\"result\": 42}\n```"],
    )
    def test_parse_structured_output_returns_non_json_unchanged(self, content):
        """Anything that is not a bare or fenced JSON document comes back as the raw string."""
        assert _parse_structured_output(content) == content

    @pytest.mark.asyncio
    @patch("src.services.agent_runtime.model_factory.create_agent_model")
    @patch("src.services.execution.autonomous_agent_executor.resolve_agent_tools")
    async def test_run_handles_tool_execution_error(
        self, mock_resolve_tools, mock_create_model, mock_session, mock_agent
    ):
        """Tool execution errors are caught and fed back to the LLM."""
        workflow_id = uuid4()
        mock_resolve_tools.return_value = (
            [_tool("broken_tool")],
            {"broken_tool": workflow_id},
        )

        mock_llm = AsyncMock()
        mock_llm.complete = AsyncMock(side_effect=[
            LLMResponse(
                content=None,
                tool_calls=[ToolCallRequest(id="tc1", name="broken_tool", arguments={})],
                finish_reason="tool_use",
                input_tokens=50,
                output_tokens=25,
            ),
            LLMResponse(
                content="Recovered from error",
                tool_calls=None,
                finish_reason="end_turn",
                input_tokens=100,
                output_tokens=50,
            ),
        ])
        mock_create_model.return_value = LegacyMockModel(mock_llm)

        with patch("src.services.execution.autonomous_agent_executor.execute_agent_workflow_tool") as mock_exec_tool:
            mock_exec_tool.side_effect = RuntimeError("Tool crashed")

            executor = AutonomousAgentExecutor(mock_session)
            result = await executor.run(
                agent=mock_agent,
                run_id=str(uuid4()),
                caller=_canonical_caller(None, fallback_organization_id=mock_agent.organization_id),
                run_user_id=None,
                run_as=None,
            )

        assert result["status"] == "completed"
        assert result["output"] == "Recovered from error"

    @pytest.mark.asyncio
    @patch("src.services.agent_runtime.model_factory.create_agent_model")
    @patch("src.services.execution.autonomous_agent_executor.resolve_agent_tools")
    async def test_delegation_uses_find_delegated_agent(
        self, mock_resolve_tools, mock_create_model, mock_session, mock_agent
    ):
        """Delegation tool calls use find_delegated_agent to resolve target."""
        # Create a delegated agent
        delegated = MagicMock()
        delegated.id = uuid4()
        delegated.name = "Sub Agent"
        delegated.is_active = True
        delegated.system_prompt = "You are a sub agent."
        delegated.tools = []
        delegated.system_tools = []
        delegated.knowledge_sources = []
        delegated.delegated_agents = []
        delegated.max_iterations = 5
        delegated.max_token_budget = 10000
        delegated.llm_profile_id = None
        delegated.llm_max_tokens = None
        delegated.organization_id = mock_agent.organization_id

        mock_agent.delegated_agents = [delegated]

        # Verify find_delegated_agent resolves correctly
        found = find_delegated_agent(mock_agent, "delegate_to_sub_agent")
        assert found is delegated
        assert find_delegated_agent(mock_agent, "delegate_to_nonexistent") is None

        # Set up the main agent to make a delegation call
        mock_resolve_tools.return_value = (
            [_tool("delegate_to_sub_agent")],
            {},
        )

        # Mock session.execute to return the re-fetched delegated agent
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = delegated
        mock_session._mock_session.execute = AsyncMock(return_value=mock_result)

        mock_llm = AsyncMock()
        mock_llm.complete = AsyncMock(side_effect=[
            # Main agent delegates
            LLMResponse(
                content=None,
                tool_calls=[ToolCallRequest(
                    id="tc1",
                    name="delegate_to_sub_agent",
                    arguments={"task": "Summarize data"},
                )],
                finish_reason="tool_use",
                input_tokens=100,
                output_tokens=50,
            ),
            # Sub agent responds (called by recursive run)
            LLMResponse(
                content="Sub agent summary",
                tool_calls=None,
                finish_reason="end_turn",
                input_tokens=80,
                output_tokens=40,
            ),
            # Main agent uses sub result
            LLMResponse(
                content="Final: Sub agent summary",
                tool_calls=None,
                finish_reason="end_turn",
                input_tokens=200,
                output_tokens=100,
            ),
        ])
        mock_create_model.return_value = LegacyMockModel(mock_llm)

        executor = AutonomousAgentExecutor(mock_session)
        result = await executor.run(
            agent=mock_agent,
            input_data={"task": "Delegate work"},
            run_id=str(uuid4()),
            caller=_canonical_caller(None, fallback_organization_id=mock_agent.organization_id),
            run_user_id=None,
            run_as=None,
        )

        assert result["status"] == "completed"
        assert "Sub agent summary" in result["output"]

    @pytest.mark.asyncio
    @patch("src.services.agent_runtime.model_factory.create_agent_model")
    @patch("src.services.execution.autonomous_agent_executor.resolve_agent_tools")
    async def test_delegation_refetches_agent_with_relationships(
        self, mock_resolve_tools, mock_create_model, mock_session, mock_agent
    ):
        """Delegation re-fetches the target agent with eager-loaded relationships.

        This prevents the greenlet_spawn error that occurs when SQLAlchemy
        tries to lazy-load relationships (tools, delegated_agents) on an agent
        that was loaded as a child of another agent's selectinload.
        """
        delegated = MagicMock()
        delegated.id = uuid4()
        delegated.name = "Troubleshooting Agent"
        delegated.is_active = True
        delegated.system_prompt = "You troubleshoot."
        delegated.tools = []
        delegated.system_tools = []
        delegated.knowledge_sources = []
        delegated.delegated_agents = []
        delegated.max_iterations = 5
        delegated.max_token_budget = 10000
        delegated.llm_profile_id = None
        delegated.llm_max_tokens = None
        delegated.organization_id = mock_agent.organization_id

        mock_agent.delegated_agents = [delegated]

        mock_resolve_tools.return_value = (
            [_tool("delegate_to_troubleshooting_agent")],
            {},
        )

        # Track the re-fetch query
        refetched_agent = MagicMock()
        refetched_agent.id = delegated.id
        refetched_agent.name = "Troubleshooting Agent"
        refetched_agent.system_prompt = "You troubleshoot."
        refetched_agent.tools = []
        refetched_agent.system_tools = []
        refetched_agent.knowledge_sources = []
        refetched_agent.delegated_agents = []
        refetched_agent.max_iterations = 5
        refetched_agent.max_token_budget = 10000
        refetched_agent.llm_profile_id = None
        refetched_agent.llm_max_tokens = None
        refetched_agent.organization_id = mock_agent.organization_id

        mock_result = MagicMock()
        mock_result.scalar_one.return_value = refetched_agent
        mock_session._mock_session.execute = AsyncMock(return_value=mock_result)

        mock_llm = AsyncMock()
        mock_llm.complete = AsyncMock(side_effect=[
            LLMResponse(
                content=None,
                tool_calls=[ToolCallRequest(
                    id="tc1",
                    name="delegate_to_troubleshooting_agent",
                    arguments={"task": "Fix the issue"},
                )],
                finish_reason="tool_use",
                input_tokens=100,
                output_tokens=50,
            ),
            LLMResponse(
                content="Issue resolved",
                tool_calls=None,
                finish_reason="end_turn",
                input_tokens=80,
                output_tokens=40,
            ),
            LLMResponse(
                content="Delegation complete: Issue resolved",
                tool_calls=None,
                finish_reason="end_turn",
                input_tokens=200,
                output_tokens=100,
            ),
        ])
        mock_create_model.return_value = LegacyMockModel(mock_llm)

        executor = AutonomousAgentExecutor(mock_session)
        result = await executor.run(
            agent=mock_agent,
            input_data={"task": "Triage this ticket"},
            run_id=str(uuid4()),
            caller=_canonical_caller(None, fallback_organization_id=mock_agent.organization_id),
            run_user_id=None,
            run_as=None,
        )

        assert result["status"] == "completed"

        # Verify session.execute was called to re-fetch the delegated agent
        execute_calls = mock_session._mock_session.execute.call_args_list
        assert len(execute_calls) >= 1, "Expected at least one session.execute call for re-fetch"

    @pytest.mark.asyncio
    @patch("src.services.agent_runtime.model_factory.create_agent_model")
    @patch("src.services.execution.autonomous_agent_executor.resolve_agent_tools")
    async def test_delegation_passes_redis_client_to_sub_executor(
        self, mock_resolve_tools, mock_create_model, mock_session, mock_agent
    ):
        """Sub-executor receives the parent's redis_client for pub/sub."""
        delegated = MagicMock()
        delegated.id = uuid4()
        delegated.name = "Sub Agent"
        delegated.is_active = True
        delegated.system_prompt = "You are a sub agent."
        delegated.tools = []
        delegated.system_tools = []
        delegated.knowledge_sources = []
        delegated.delegated_agents = []
        delegated.max_iterations = 5
        delegated.max_token_budget = 10000
        delegated.llm_profile_id = None
        delegated.llm_max_tokens = None
        delegated.organization_id = mock_agent.organization_id

        mock_agent.delegated_agents = [delegated]

        mock_resolve_tools.return_value = (
            [_tool("delegate_to_sub_agent")],
            {},
        )

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = delegated
        mock_session._mock_session.execute = AsyncMock(return_value=mock_result)

        mock_llm = AsyncMock()
        mock_llm.complete = AsyncMock(side_effect=[
            LLMResponse(
                content=None,
                tool_calls=[ToolCallRequest(
                    id="tc1", name="delegate_to_sub_agent",
                    arguments={"task": "Do work"},
                )],
                finish_reason="tool_use",
                input_tokens=100, output_tokens=50,
            ),
            LLMResponse(
                content="Done",
                tool_calls=None, finish_reason="end_turn",
                input_tokens=80, output_tokens=40,
            ),
            LLMResponse(
                content="All done",
                tool_calls=None, finish_reason="end_turn",
                input_tokens=200, output_tokens=100,
            ),
        ])
        mock_create_model.return_value = LegacyMockModel(mock_llm)

        mock_redis = _redis_with_transactional_pipeline()
        executor = AutonomousAgentExecutor(mock_session, redis_client=mock_redis)

        with patch.object(
            AutonomousAgentExecutor, "__init__", wraps=AutonomousAgentExecutor.__init__
        ) as mock_init:
            # Re-init our executor since we patched __init__
            mock_init.reset_mock()
            result = await executor.run(
                agent=mock_agent,
                input_data={"task": "Delegate"},
                run_id=str(uuid4()),
                caller=_canonical_caller(None, fallback_organization_id=mock_agent.organization_id),
                run_user_id=None,
                run_as=None,
            )

        assert result["status"] == "completed"
        # Verify the sub-executor was constructed with redis_client
        sub_init_calls = [
            c for c in mock_init.call_args_list
            if c.kwargs.get("redis_client") is mock_redis
            or (len(c.args) > 2 and c.args[2] is mock_redis)
        ]
        assert len(sub_init_calls) >= 1, "Sub-executor should receive parent's redis_client"

    @pytest.mark.asyncio
    @patch("src.services.agent_runtime.model_factory.create_agent_model")
    @patch("src.services.execution.autonomous_agent_executor.resolve_agent_tools")
    async def test_delegation_respects_depth_limit(
        self, mock_resolve_tools, mock_create_model, mock_session, mock_agent
    ):
        """Delegation fails gracefully when depth limit is exceeded."""
        delegated = MagicMock()
        delegated.id = uuid4()
        delegated.name = "Deep Agent"
        delegated.is_active = True
        mock_agent.delegated_agents = [delegated]

        mock_resolve_tools.return_value = (
            [_tool("delegate_to_deep_agent")],
            {},
        )

        mock_llm = AsyncMock()
        mock_llm.complete = AsyncMock(side_effect=[
            LLMResponse(
                content=None,
                tool_calls=[ToolCallRequest(
                    id="tc1", name="delegate_to_deep_agent",
                    arguments={"task": "Go deeper"},
                )],
                finish_reason="tool_use",
                input_tokens=100, output_tokens=50,
            ),
            LLMResponse(
                content="Hit the limit",
                tool_calls=None, finish_reason="end_turn",
                input_tokens=80, output_tokens=40,
            ),
        ])
        mock_create_model.return_value = LegacyMockModel(mock_llm)

        # Start at max depth — delegation should be rejected immediately
        executor = AutonomousAgentExecutor(
            mock_session, _delegation_depth=MAX_DELEGATION_DEPTH
        )
        result = await executor.run(
            agent=mock_agent,
            input_data={"task": "Deep delegation"},
            run_id=str(uuid4()),
            caller=_canonical_caller(None, fallback_organization_id=mock_agent.organization_id),
            run_user_id=None,
            run_as=None,
        )

        assert result["status"] == "completed"
        # The runtime returned the depth-limit result to the model, which then
        # made the bounded follow-up request instead of spawning a child.
        assert mock_llm.complete.call_count == 2

    @pytest.mark.asyncio
    @patch("src.services.agent_runtime.model_factory.create_agent_model")
    @patch("src.services.execution.autonomous_agent_executor.resolve_agent_tools")
    async def test_delegation_timeout(
        self, mock_resolve_tools, mock_create_model, mock_session, mock_agent
    ):
        """Delegation returns timeout error when sub-executor takes too long."""
        delegated = MagicMock()
        delegated.id = uuid4()
        delegated.name = "Slow Agent"
        delegated.is_active = True
        delegated.system_prompt = "You are slow."
        delegated.tools = []
        delegated.system_tools = []
        delegated.knowledge_sources = []
        delegated.delegated_agents = []
        delegated.max_iterations = 5
        delegated.max_token_budget = 10000
        delegated.llm_profile_id = None
        delegated.llm_max_tokens = None
        delegated.organization_id = mock_agent.organization_id

        mock_agent.delegated_agents = [delegated]

        mock_resolve_tools.return_value = (
            [_tool("delegate_to_slow_agent")],
            {},
        )

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = delegated
        mock_session._mock_session.execute = AsyncMock(return_value=mock_result)

        mock_llm = AsyncMock()
        mock_llm.complete = AsyncMock(side_effect=[
            LLMResponse(
                content=None,
                tool_calls=[ToolCallRequest(
                    id="tc1", name="delegate_to_slow_agent",
                    arguments={"task": "Take forever"},
                )],
                finish_reason="tool_use",
                input_tokens=100, output_tokens=50,
            ),
            # After timeout error, LLM responds
            LLMResponse(
                content="The delegation timed out",
                tool_calls=None, finish_reason="end_turn",
                input_tokens=200, output_tokens=100,
            ),
        ])
        mock_create_model.return_value = LegacyMockModel(mock_llm)

        executor = AutonomousAgentExecutor(mock_session)

        # Patch only the delegation deadline. Patching every asyncio.wait_for
        # call also intercepts Redis transport waits and leaks their coroutine.
        original_wait_for = asyncio.wait_for

        async def mock_wait_for(coro, timeout):
            if timeout == DELEGATION_TIMEOUT_SECONDS:
                coro.close()
                raise asyncio.TimeoutError()
            return await original_wait_for(coro, timeout)

        with patch("src.services.execution.autonomous_agent_executor.asyncio.wait_for", mock_wait_for):
            result = await executor.run(
                agent=mock_agent,
                input_data={"task": "Delegate to slow agent"},
                run_id=str(uuid4()),
                caller=_canonical_caller(None, fallback_organization_id=mock_agent.organization_id),
                run_user_id=None,
                run_as=None,
            )

        assert result["status"] == "completed"
        assert "timed out" in result["output"].lower() or result["output"] == "The delegation timed out"

    @pytest.mark.asyncio
    @patch("src.services.agent_runtime.model_factory.create_agent_model")
    @patch("src.services.execution.autonomous_agent_executor.resolve_agent_tools")
    async def test_unknown_tool_gets_one_bounded_model_retry(
        self, mock_resolve_tools, mock_create_model, mock_session, mock_agent
    ):
        """A hallucinated tool name gets one budgeted correction request."""
        mock_resolve_tools.return_value = (
            [_tool("some_tool")],
            {},  # No workflow ID mappings — tool lookup will fail
        )

        mock_llm = AsyncMock()
        mock_llm.complete = AsyncMock(side_effect=[
            LLMResponse(
                content=None,
                tool_calls=[ToolCallRequest(
                    id="tc1", name="nonexistent_tool", arguments={},
                )],
                finish_reason="tool_use",
                input_tokens=100, output_tokens=50,
            ),
            LLMResponse(
                content="Recovered",
                tool_calls=None, finish_reason="end_turn",
                input_tokens=80, output_tokens=40,
            ),
        ])
        mock_create_model.return_value = LegacyMockModel(mock_llm)

        executor = AutonomousAgentExecutor(mock_session)
        result = await executor.run(
            agent=mock_agent,
            run_id=str(uuid4()),
            caller=_canonical_caller(None, fallback_organization_id=mock_agent.organization_id),
            run_user_id=None,
            run_as=None,
        )

        assert result["status"] == "completed"
        assert result["output"] == "Recovered"
        assert mock_llm.complete.call_count == 2
        assert not any(
            step["type"] in {"tool_call", "tool_error"}
            for step in executor._pending_steps
        )

    @pytest.mark.asyncio
    @patch("src.services.agent_runtime.model_factory.create_agent_model")
    @patch("src.services.execution.autonomous_agent_executor.resolve_agent_tools")
    async def test_delegation_creates_child_agent_run(
        self, mock_resolve_tools, mock_create_model, mock_session, mock_agent
    ):
        """Delegation creates a child AgentRun with parent_run_id set."""
        delegated = MagicMock()
        delegated.id = uuid4()
        delegated.name = "Child Agent"
        delegated.is_active = True
        delegated.system_prompt = "You are a child."
        delegated.tools = []
        delegated.system_tools = []
        delegated.knowledge_sources = []
        delegated.delegated_agents = []
        delegated.max_iterations = 5
        delegated.max_token_budget = 10000
        delegated.llm_profile_id = None
        delegated.llm_max_tokens = None
        delegated.organization_id = mock_agent.organization_id

        mock_agent.delegated_agents = [delegated]

        mock_resolve_tools.return_value = (
            [_tool("delegate_to_child_agent")],
            {},
        )

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = delegated
        mock_session._mock_session.execute = AsyncMock(return_value=mock_result)

        mock_llm = AsyncMock()
        mock_llm.complete = AsyncMock(side_effect=[
            LLMResponse(
                content=None,
                tool_calls=[ToolCallRequest(
                    id="tc1", name="delegate_to_child_agent",
                    arguments={"task": "Do work"},
                )],
                finish_reason="tool_use",
                input_tokens=100, output_tokens=50,
            ),
            # Sub agent responds
            LLMResponse(
                content="Child done",
                tool_calls=None, finish_reason="end_turn",
                input_tokens=80, output_tokens=40,
            ),
            # Main agent finishes
            LLMResponse(
                content="All done",
                tool_calls=None, finish_reason="end_turn",
                input_tokens=200, output_tokens=100,
            ),
        ])
        mock_create_model.return_value = LegacyMockModel(mock_llm)

        parent_run_id = str(uuid4())
        actor = ActingUser(
            user_id=str(uuid4()),
            email="actor@example.com",
            name="Actor",
            organization_id=mock_agent.organization_id,
            is_platform_admin=False,
            is_external=False,
            is_provider_org=False,
        )
        executor = AutonomousAgentExecutor(mock_session)
        result = await executor.run(
            agent=mock_agent,
            input_data={"task": "Delegate"},
            run_id=parent_run_id,
            caller=_canonical_caller(None, fallback_organization_id=mock_agent.organization_id),
            run_user_id=None,
            run_as=None,
            acting=actor,
        )

        assert result["status"] == "completed"

        # Find AgentRun objects added to session (not AgentRunStep)
        from src.models.orm.agent_runs import AgentRun
        add_calls = mock_session._mock_session.add.call_args_list
        agent_run_adds = [
            c[0][0] for c in add_calls
            if isinstance(c[0][0], AgentRun)
        ]
        assert len(agent_run_adds) >= 1, "Should create a child AgentRun"

        child_run = agent_run_adds[0]
        assert child_run.trigger_type == "delegation"
        assert child_run.parent_run_id is not None
        assert str(child_run.parent_run_id) == parent_run_id
        assert child_run.agent_id == delegated.id
        assert child_run.acting_user_id == UUID(actor.user_id)

    @pytest.mark.asyncio
    @patch("src.services.agent_runtime.model_factory.create_agent_model")
    @patch("src.services.execution.autonomous_agent_executor.resolve_agent_tools")
    async def test_cancellation_check_between_iterations(
        self, mock_resolve_tools, mock_create_model, mock_session, mock_agent
    ):
        """Executor stops when Redis cancel flag is set between iterations."""
        mock_resolve_tools.return_value = (
            [_tool("my_tool")],
            {"my_tool": uuid4()},
        )

        # LLM returns tool calls (would loop), but cancel flag stops it
        mock_llm = AsyncMock()
        mock_llm.complete = AsyncMock(side_effect=[
            LLMResponse(
                content=None,
                tool_calls=[ToolCallRequest(id="tc1", name="my_tool", arguments={})],
                finish_reason="tool_use",
                input_tokens=100, output_tokens=50,
            ),
            # Should never reach this — cancelled before second iteration
            LLMResponse(
                content="Should not reach",
                tool_calls=None, finish_reason="end_turn",
                input_tokens=80, output_tokens=40,
            ),
        ])
        mock_create_model.return_value = LegacyMockModel(mock_llm)

        # Mock Redis client to return cancel flag after first iteration
        mock_redis = _redis_with_transactional_pipeline()
        call_count = 0

        async def mock_get(key):
            nonlocal call_count
            call_count += 1
            # First call: not cancelled (before first iteration)
            # Second call: not cancelled (between tool calls in first iteration)
            # Third call: cancelled (before second iteration)
            if call_count >= 3:
                return "1"
            return None

        mock_redis.get = mock_get

        with patch("src.services.execution.autonomous_agent_executor.execute_agent_workflow_tool") as mock_exec_tool:
            mock_exec_tool.return_value = MagicMock(result="ok", status=MagicMock(value="completed"))

            executor = AutonomousAgentExecutor(mock_session, redis_client=mock_redis)
            result = await executor.run(
                agent=mock_agent,
                run_id=str(uuid4()),
                caller=_canonical_caller(None, fallback_organization_id=mock_agent.organization_id),
                run_user_id=None,
                run_as=None,
            )

        assert result["status"] == "cancelled"
        # Should have only called LLM once (second iteration was cancelled)
        assert mock_llm.complete.call_count == 1

    @pytest.mark.asyncio
    @patch("src.services.agent_runtime.model_factory.create_agent_model")
    @patch("src.services.execution.autonomous_agent_executor.resolve_agent_tools")
    async def test_cancellation_without_redis_does_nothing(
        self, mock_resolve_tools, mock_create_model, mock_session, mock_agent
    ):
        """Without redis_client, cancellation checks return False and execution continues."""
        mock_resolve_tools.return_value = ([], {})

        mock_llm = AsyncMock()
        mock_llm.complete = AsyncMock(return_value=LLMResponse(
            content="Done",
            tool_calls=None, finish_reason="end_turn",
            input_tokens=100, output_tokens=50,
        ))
        mock_create_model.return_value = LegacyMockModel(mock_llm)

        # No redis_client — cancellation checks should be no-ops
        executor = AutonomousAgentExecutor(mock_session, redis_client=None)
        result = await executor.run(
            agent=mock_agent,
            run_id=str(uuid4()),
            caller=_canonical_caller(None, fallback_organization_id=mock_agent.organization_id),
            run_user_id=None,
            run_as=None,
        )

        assert result["status"] == "completed"


def _contoso_lead(organization_id) -> dict:
    """The person who started the run (the initiator)."""
    return {
        "user_id": str(uuid4()),
        "email": "helpdesk.lead@contoso.example",
        "name": "Contoso Helpdesk Lead",
        "organization_id": str(organization_id),
        "is_superuser": True,
    }


def _contoso_portal_user(organization_id) -> ActingUser:
    """A Run As user as the consumer loads it from the database."""
    return ActingUser(
        user_id=str(uuid4()),
        email="portal.user@contoso.example",
        name="Contoso Portal User",
        organization_id=organization_id,
        is_platform_admin=False,
        is_external=True,
        is_provider_org=False,
    )


def _calls_one_tool(name: str) -> LegacyMockModel:
    llm = AsyncMock()
    llm.complete = AsyncMock(side_effect=[
        LLMResponse(
            content=None,
            tool_calls=[ToolCallRequest(id="tc1", name=name, arguments={})],
            finish_reason="tool_use",
            input_tokens=10,
            output_tokens=5,
        ),
        LLMResponse(
            content="Done",
            tool_calls=None,
            finish_reason="end_turn",
            input_tokens=10,
            output_tokens=5,
        ),
    ])
    return LegacyMockModel(llm)


class TestRunAsActingUser:
    """Every tool and delegated child of a run uses its acting user."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("with_run_as", [True, False], ids=["run_as", "caller"])
    @patch("src.services.agent_runtime.model_factory.create_agent_model")
    @patch("src.services.execution.autonomous_agent_executor.resolve_agent_tools")
    async def test_workflow_tool_launch_keeps_original_caller_when_actor_differs(
        self, mock_resolve_tools, mock_create_model, mock_session, mock_agent, with_run_as
    ):
        contoso, provider = uuid4(), uuid4()
        mock_agent.organization_id = contoso
        caller_data = _contoso_lead(provider)
        caller = _canonical_caller(caller_data)
        run_user_id = caller.principal.user_id
        run_as = _contoso_portal_user(contoso) if with_run_as else None
        workflow_id = uuid4()
        mock_resolve_tools.return_value = ([_tool("contoso_lookup")], {"contoso_lookup": workflow_id})
        mock_create_model.return_value = _calls_one_tool("contoso_lookup")
        run_id = str(uuid4())

        with patch(
            "src.services.execution.autonomous_agent_executor.execute_agent_workflow_tool",
            new_callable=AsyncMock,
            return_value=MagicMock(
                execution_id=str(uuid4()), status=ExecutionStatus.SUCCESS, result={"ok": True}
            ),
        ) as launch:
            await AutonomousAgentExecutor(mock_session).run(
                agent=mock_agent, run_id=run_id, caller=caller,
                run_user_id=run_user_id, run_as=run_as,
            )

        launch.assert_awaited_once_with(
            agent_id=mock_agent.id, workflow_id=workflow_id, parameters={}, caller=caller,
            artifact_workspace_id=run_id,
        )


    @pytest.mark.asyncio
    @pytest.mark.parametrize("with_run_as", [True, False], ids=["run_as", "caller"])
    @patch("src.services.agent_runtime.model_factory.create_agent_model")
    @patch("src.services.execution.autonomous_agent_executor.resolve_agent_tools")
    async def test_system_tool_context_uses_original_caller_despite_run_as_actor(
        self, mock_resolve_tools, mock_create_model, mock_session, mock_agent, with_run_as
    ):
        contoso, provider = uuid4(), uuid4()
        mock_agent.organization_id = contoso
        mock_agent.system_tools = ["contoso_system_tool"]
        mock_agent.knowledge_sources = ["contoso-kb"]
        caller_data = _contoso_lead(provider)
        caller = _canonical_caller(caller_data)
        run_user_id = caller.principal.user_id
        run_as = _contoso_portal_user(contoso) if with_run_as else None
        mock_resolve_tools.return_value = ([_tool("contoso_system_tool")], {})
        mock_create_model.return_value = _calls_one_tool("contoso_system_tool")
        contexts = []

        async def system_tool(context):
            contexts.append(context)
            return "ok"

        with patch(
            "src.services.mcp_server.server.get_system_tool_function",
            return_value=system_tool,
        ):
            await AutonomousAgentExecutor(mock_session).run(
                agent=mock_agent,
                run_id=str(uuid4()),
                caller=caller,
                run_user_id=run_user_id,
                run_as=run_as,
            )

        [context] = contexts
        seen = (
            context.user_id,
            context.user_email,
            context.user_name,
            context.org_id,
            context.is_platform_admin,
            context.is_external,
            context.is_provider_org,
            context.run_user_id,
        )
        assert seen == (
            run_user_id,
            "helpdesk.lead@contoso.example",
            "Contoso Helpdesk Lead",
            provider,
            True,
            False,
            False,
            None,
        )
        assert context.accessible_namespaces == ["contoso-kb"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("with_run_as", [True, False], ids=["run_as", "caller"])
    @patch("src.services.agent_runtime.model_factory.create_agent_model")
    @patch("src.services.execution.autonomous_agent_executor.resolve_agent_tools")
    async def test_delegation_hands_the_child_the_same_run_as(
        self, mock_resolve_tools, mock_create_model, mock_session, mock_agent, with_run_as
    ):
        contoso = uuid4()
        mock_agent.organization_id = contoso
        caller_data = _contoso_lead(contoso)
        caller = _canonical_caller(caller_data)
        run_user_id = caller.principal.user_id
        run_as = _contoso_portal_user(contoso) if with_run_as else None
        mock_agent.delegated_agents = [SimpleNamespace(
            id=uuid4(), name="Contoso Specialist", is_active=True,
        )]
        mock_resolve_tools.return_value = ([_tool("delegate_to_contoso_specialist")], {})
        mock_create_model.return_value = _calls_one_tool("delegate_to_contoso_specialist")
        run_id = str(uuid4())

        with patch.object(
            AutonomousAgentExecutor,
            "run_delegation",
            new_callable=AsyncMock,
            return_value=DelegationOutcome(
                child_run_id=uuid4(),
                agent_name="Contoso Specialist",
                status="completed",
                output="checked",
                error=None,
                duration_ms=5,
            ),
        ) as mock_run_delegation:
            await AutonomousAgentExecutor(mock_session).run(
                agent=mock_agent,
                run_id=run_id,
                caller=caller,
                run_user_id=run_user_id,
                run_as=run_as,
            )

        mock_run_delegation.assert_awaited_once_with(
            parent_agent=mock_agent,
            tool_call=ToolCallRequest(
                id="tc1", name="delegate_to_contoso_specialist", arguments={}
            ),
            parent_run_id=run_id,
            caller=caller,
            acting_user_id=(
                UUID(run_as.user_id) if run_as else caller.principal.user_id
            ),
            run_user_id=run_user_id,
            run_as=run_as,
            agent_execution_mode="delegated",
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("with_run_as", [True, False], ids=["run_as", "caller"])
    async def test_delegated_child_row_keeps_run_as_caller_and_run_user(
        self, mock_session, mock_agent, with_run_as, authorized_agent_runtime
    ):
        contoso, provider = uuid4(), uuid4()
        delegated = MagicMock()
        delegated.id = uuid4()
        delegated.name = "Contoso Specialist"
        delegated.organization_id = None
        delegated.max_iterations = 5
        delegated.max_token_budget = 1000
        delegated.llm_profile_id = None
        # A Global parent: the child's organization follows the acting user.
        mock_agent.organization_id = None
        mock_agent.delegated_agents = [delegated]
        query_result = MagicMock()
        query_result.scalar_one_or_none.return_value = delegated
        mock_session._mock_session.execute = AsyncMock(return_value=query_result)
        created_runs: list[AgentRun] = []

        def capture_add(value):
            if isinstance(value, AgentRun):
                created_runs.append(value)

        mock_session._mock_session.add.side_effect = capture_add

        async def get_created(model, run_id):
            if model is AgentRun and created_runs and created_runs[0].id == run_id:
                return created_runs[0]
            return None

        mock_session._mock_session.get.side_effect = get_created
        caller_data = _contoso_lead(provider)
        caller = _canonical_caller(caller_data)
        run_user_id = caller.principal.user_id
        run_as = _contoso_portal_user(contoso) if with_run_as else None
        executor = AutonomousAgentExecutor(mock_session)

        with (
            patch.object(
                AutonomousAgentExecutor,
                "run",
                new_callable=AsyncMock,
                return_value={"output": "checked", "status": "completed"},
            ) as mock_child_run,
            patch(
                "src.services.execution.summary_dispatch.stage_summary",
                new_callable=AsyncMock,
                return_value=None,
            ),
        ):
            await executor.run_delegation(
                parent_agent=mock_agent,
                tool_call=ToolCallRequest(
                    id="tc1",
                    name="delegate_to_contoso_specialist",
                    arguments={"task": "Check the mailbox"},
                ),
                parent_run_id=str(uuid4()),
                caller=caller,
                acting_user_id=(
                    UUID(run_as.user_id) if run_as else caller.principal.user_id
                ),
                run_user_id=run_user_id,
                run_as=run_as,
            )

        [child] = created_runs
        assert child.caller_user_id == str(caller.principal.user_id)
        assert child.caller_email == "helpdesk.lead@contoso.example"
        assert child.caller_name == "Contoso Helpdesk Lead"
        assert child.run_user_id == run_user_id
        if run_as is not None:
            target = UUID(run_as.user_id)
            assert child.run_as_user_id == target
            assert child.acting_user_id == target
            assert child.org_id == contoso
        else:
            assert child.run_as_user_id is None
            assert child.acting_user_id == caller.principal.user_id
            assert child.org_id == provider
        assert mock_child_run.await_args is not None
        assert mock_child_run.await_args.kwargs["run_as"] == run_as
        assert mock_child_run.await_args.kwargs["caller"] is authorized_agent_runtime.child_caller
        assert mock_child_run.await_args.kwargs["run_user_id"] == run_user_id
