"""
Agent Executor Service

Handles the chat completion loop for AI agents, including:
- Message history management
- Tool execution via workflow runner
- Streaming responses
- Token usage tracking
- @mention agent switching
- AI-based message routing
- Agent delegation
"""

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Any, TypeAlias
from uuid import UUID, uuid4

from pydantic_ai import Agent as PydanticAgent, AgentRunResultEvent
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.messages import (
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.usage import RunUsage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased, selectinload

from shared.chat_context import store_chat_context_usage
from src.services.authorization.enforce import Caller
from src.models.contracts.agents import (
    ChatContextUsage,
    SubagentActivity,
    ChatStreamChunk,
    ContextWarning,
    ToolCall,
    ToolProgress,
    ToolResult,
)
from src.models.enums import ADDRESSED_CHANNEL, AgentAccessLevel, MessageRole
from src.models.orm import Agent, Conversation, Message, MessageAttachment
from src.models.orm.agents import ConversationToolInvocation
from src.services.ai_model_service import AIModelService
from src.services.conversation_messages import add_conversation_message
from src.services.conversation_tool_invocations import finish_chat_call, record_call
from src.services.llm import (
    LLMMessage,
    LLMInputFile,
    ToolCallRequest,
    ToolDefinition,
    get_llm_client,
)
from src.services.llm.pydantic_client import PydanticAIClient
from src.services.agent_runtime import (
    AgentRunBudget,
    BifrostToolset,
    ModelCallEvent,
    bound_tool_result_for_model,
    build_chain_model,
    build_runtime_capabilities,
    provider_reported_cost,
    reasoning_tokens,
)
from src.services.model_capabilities import should_offer_tool_calling
from src.services.model_pricing import chain_context_window, config_context_window
from src.services.model_catalog import get_model_catalog
from src.services.agent_runtime.model_factory import provider_name_for_config
from src.services.agent_runtime.composition import build_agent_composition
from src.services.agent_runtime.tool_policy import (
    CODE_MODE_AUDIT_METADATA_KEY,
    CODE_MODE_NESTED_TOOL_CALL_IDS_KEY,
    build_automatic_code_mode_capabilities,
    code_mode_nested_tool_call_ids_from_audit,
)
from src.services.agent_runtime.toolset import (
    code_mode_safe_name_map,
    get_code_mode_tool_result_scope,
)
from src.services.ai_behavior_service import (
    AgentExecutionMode,
    AIBehaviorService,
    DEFAULT_AGENT_EXECUTION_MODE,
)
from src.services.capabilities.catalog import resolve_capability_route
from src.services.execution.agent_helpers import (
    find_delegated_agent,
    resolve_agent_tools,
)
from src.services.execution.agent_workflow_tools import (
    execute_agent_workflow_tool,
    workflow_failure_receipt,
)
from src.services.authorization.callers import refresh_caller
from src.services.authorization.agent_runtime import (
    AgentRuntimeAuthorizationError,
    authorize_agent_execution,
    authorize_agentless_ai,
    authorize_chat_execution,
)
from src.services.execution.autonomous_agent_executor import (
    AutonomousAgentExecutor,
    ToolError,
)
from src.services.knowledge.search_budget import (
    KNOWLEDGE_FULL_CONTENT_HINT,
    KnowledgeSearchBudget,
    build_compact_knowledge_document,
    clamp_knowledge_result_limit,
    compact_knowledge_metadata,
    knowledge_search_rejection_payload,
    parse_knowledge_followup,
    select_novel_knowledge_evidence,
)
from src.services.mcp_client import dispatch as mcp_dispatch
from src.services.mcp_client.errors import (
    MisconfigError,
    NeedsReauthError,
    ToolDispatchError,
)

logger = logging.getLogger(__name__)

ToolKey: TypeAlias = tuple[int, str, str | None]


def _serialize_for_json(value: Any) -> str:
    """Serialize a value to JSON string, handling Pydantic models.

    Uses pydantic_core for robust serialization that handles nested models,
    falling back to str() for unknown types.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    import pydantic_core

    return pydantic_core.to_json(value, fallback=str).decode()


def _serialize_tool_result_for_history(tool_result: ToolResult) -> str:
    """Serialize what the parent model sees, with failures taking precedence."""
    if tool_result.error:
        return bound_tool_result_for_model(_serialize_for_json({
            "error": tool_result.error,
            "result": tool_result.result,
            **(tool_result.metadata or {}),
        }))
    return bound_tool_result_for_model(_serialize_for_json(tool_result.result))


def _serialize_tool_result_for_runtime(tool_result: ToolResult) -> str:
    """Return the complete serialized receipt to BifrostToolset.

    Ordinary calls are bounded there. CodeMode's scoped nested dispatch keeps
    this exact serialized representation until it projects one bounded outer
    ``run_code`` result, while chat persistence always uses the history helper.
    """
    if tool_result.error:
        return _serialize_for_json(
            {
                "error": tool_result.error,
                "result": tool_result.result,
                **(tool_result.metadata or {}),
            }
        )
    return _serialize_for_json(tool_result.result)


def _viewer_tool_result(tool_result: ToolResult) -> Any:
    """Build the durable viewer receipt for a completed Chat tool call."""
    if not tool_result.error:
        return tool_result.result

    receipt: dict[str, Any] = {
        "error": tool_result.error,
        "result": tool_result.result,
    }
    if tool_result.error_type:
        receipt["error_type"] = tool_result.error_type
    if tool_result.metadata:
        receipt["metadata"] = tool_result.metadata
    return receipt


def _tool_result_from_framework_part(
    tool_call: ToolCall, part: ToolReturnPart[Any]
) -> ToolResult:
    """Map a Pydantic AI framework result to Bifrost's persisted receipt."""
    is_error = part.outcome != "success"
    return ToolResult(
        tool_call_id=tool_call.id,
        tool_name=part.tool_name,
        result=None if is_error else part.content,
        error=_serialize_for_json(part.content) if is_error else None,
    )


# Fallback system prompt (used if no config set)
FALLBACK_SYSTEM_PROMPT = """You are a helpful AI assistant. You can help users with a variety of tasks including answering questions, providing information, and having general conversations.

Be concise, accurate, and helpful in your responses."""


class AgentExecutor:
    """
    Executes agent conversations with tool calling support.

    Manages the loop between:
    1. User message
    2. LLM completion (may request tool calls)
    3. Tool execution
    4. LLM completion with tool results
    5. Final response
    """

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]):
        self._session_factory = session_factory
        self._tool_workflow_id_map: dict[str, UUID] = {}  # normalized tool name → workflow UUID
        self._knowledge_search_budget = KnowledgeSearchBudget()
        self._active_usage: RunUsage | None = None
        self._active_budget: AgentRunBudget | None = None
        self._active_llm_model: str | None = None
        self._active_failover_path: list[str] | None = None
        self._run_user_id: UUID | None = None
        self.input_question: str | None = None
        self._agent_execution_mode: AgentExecutionMode = DEFAULT_AGENT_EXECUTION_MODE

    @asynccontextmanager
    async def _db(self):
        """Short-lived DB session for discrete operations."""
        async with self._session_factory() as session:
            yield session
            await session.commit()

    async def chat(
        self,
        agent: Agent | None,
        conversation: Conversation,
        user_message: str,
        *,
        stream: bool = True,
        enable_routing: bool = True,
        scheduled: bool = False,
        routine_timezone: str | None = None,
        addressed: bool = False,
        allow_input_request: bool = False,
        input_answer: bool = False,
        local_id: str | None = None,
        caller: Caller,
        attachment_ids: list[UUID] | None = None,
        model_profile_id: UUID | None = None,
        user_message_id: UUID | None = None,
        run_user_id: UUID | None,
        agent_execution_mode: AgentExecutionMode | None = None,
        chat_run_id: UUID | None = None,
    ) -> AsyncIterator[ChatStreamChunk]:
        """
        Process a user message and generate a response.

        This is a streaming generator that yields ChatStreamChunk objects
        as the response is generated.

        Args:
            agent: The agent handling this conversation (None for agentless chat)
            conversation: The conversation context
            user_message: The user's message text
            stream: Whether to stream the response (default True)
            enable_routing: Whether to interpret an explicit @mention for this turn
            caller: Canonical caller for authorization and effect attribution
            user_message_id: Persisted user message id when the caller already
                inserted the user row before invoking chat.
            run_user_id: Who the chat run is for (shared.run_lineage); its tool
                calls and delegations run for the same user.

        Yields:
            ChatStreamChunk objects with response content, tool calls, etc.
        """
        from src.services.agent_router import AgentRouter

        start_time = time.time()
        model_name = None
        chain = None
        self._knowledge_search_budget.reset()
        self.input_question = None
        self._run_user_id = run_user_id
        async with self._db() as session:
            if not addressed:
                caller = await authorize_chat_execution(session, caller)
            if agent is None:
                caller = await authorize_agentless_ai(session, caller)
            else:
                caller, agent = await authorize_agent_execution(session, caller, agent.id)
            self._agent_execution_mode = (
                agent_execution_mode
                if agent_execution_mode is not None
                else await AIBehaviorService(session).get_agent_execution_mode()
            )
        router = AgentRouter(
            self._session_factory,
            caller=caller,
        )

        try:
            async with self._db() as session:
                model_service = AIModelService(session)
                chat_profile, resolved_config, model_capabilities = await model_service.resolve_chat_profile(
                    model_profile_id
                )
                image_generation_enabled = await model_service.has_assignment("image_generation")
                video_generation_enabled = await model_service.has_assignment("video_generation")
            model_override = resolved_config.model

            if attachment_ids:
                from src.services.chat_attachments import (
                    IMAGE_CONTENT_TYPES,
                    PDF_CONTENT_TYPES,
                )

                async with self._db() as session:
                    attachment_result = await session.execute(
                        select(MessageAttachment)
                        .where(MessageAttachment.artifact_id.in_(attachment_ids))
                        .where(MessageAttachment.conversation_id == conversation.id)
                    )
                    selected_attachments = attachment_result.scalars().all()
                if any(
                    attachment.content_type in IMAGE_CONTENT_TYPES
                    for attachment in selected_attachments
                ) and not model_capabilities.image_input:
                    raise ValueError(
                        f"Model profile '{chat_profile.name}' is not configured for image input. "
                        "Choose another model profile or ask an administrator to verify its capabilities."
                    )
                if any(
                    attachment.content_type in PDF_CONTENT_TYPES
                    for attachment in selected_attachments
                ) and not model_capabilities.pdf_input:
                    raise ValueError(
                        f"Model profile '{chat_profile.name}' is not configured for PDF input. "
                        "Choose another model profile or ask an administrator to verify its capabilities."
                    )

            if enable_routing:
                mentioned_agent = await router.parse_mention(user_message)
                if mentioned_agent is not None:
                    user_message = router.strip_mention(user_message)
                    agent = mentioned_agent

            # 3. Save user message unless the caller already persisted it.
            if user_message_id is None:
                user_msg = await self._save_message(
                    conversation_id=conversation.id,
                    role=MessageRole.USER,
                    content=user_message,
                    local_id=local_id,
                    attachment_ids=attachment_ids,
                )
                user_message_uuid = user_msg.id
            else:
                user_message_uuid = user_message_id

            # 3b. Generate assistant message ID upfront and send message_start
            assistant_message_id = uuid4()
            yield ChatStreamChunk(
                type="message_start",
                user_message_id=str(user_message_uuid),
                assistant_message_id=str(assistant_message_id),
                local_id=local_id,
            )

            # 4. Get tool definitions for this agent (empty if agentless)
            #
            # ``caller_user_id`` propagates here so MCP tools that bind to
            # per-user OAuth can be filtered correctly. For chat we always
            # have a user — the conversation owner. The caller threads
            # all the way through to ``mcp_dispatch.invoke`` so the
            # auth-resolution layer makes the user-vs-service decision
            # Tool selection may use the effect actor for per-user OAuth, but
            # authorization at every dispatch refreshes the canonical Caller.
            caller_user_id = caller.principal.user_id
            tool_definitions = (
                await self._get_agent_tools(agent, caller_user_id=caller_user_id)
                if agent
                else []
            )
            chat_artifact_tool_names: set[str] = set()
            input_tool_name = "request_conversation_input"
            if not should_offer_tool_calling(model_capabilities):
                tool_definitions = []
            elif addressed and allow_input_request:
                tool_definitions = [definition for definition in tool_definitions if definition.name != input_tool_name]
                tool_definitions.append(ToolDefinition(
                    name=input_tool_name,
                    description="Ask the current verified author one question and end this turn. "
                    "The answer will arrive in a later turn in the same conversation.",
                    parameters={
                        "type": "object",
                        "properties": {"question": {"type": "string", "minLength": 1, "maxLength": 4000}},
                        "required": ["question"],
                        "additionalProperties": False,
                    },
                ))
            elif scheduled and agent is not None:
                tool_definitions = [
                    definition for definition in tool_definitions
                    if (route := resolve_capability_route(agent, definition.name, self._tool_workflow_id_map))
                    and route.source != "delegation"
                ]
            elif not addressed and not scheduled:
                from src.services.chat_artifacts import artifact_tool_definitions

                existing_tool_names = {definition.name for definition in tool_definitions}
                chat_artifact_definitions = [
                    definition
                    for definition in artifact_tool_definitions(
                        image_generation_enabled=image_generation_enabled,
                        video_generation_enabled=video_generation_enabled,
                    )
                    if definition.name not in existing_tool_names
                ]
                tool_definitions.extend(chat_artifact_definitions)
                chat_artifact_tool_names = {definition.name for definition in chat_artifact_definitions}
            memory_tool_names: set[str] = set()
            if chat_run_id is not None and not scheduled and should_offer_tool_calling(model_capabilities):
                from src.services.chat_memory import chat_memory_tools

                async with self._db() as session:
                    memory_tools = await chat_memory_tools(session, caller, conversation.id)
                existing_names = {tool.name for tool in tool_definitions}
                memory_tool_names = {tool.name for tool in memory_tools} - existing_names
                tool_definitions.extend(tool for tool in memory_tools if tool.name in memory_tool_names)

            from src.services.chat_routines import SCHEDULE_ROUTINE, routine_tool

            offer_routine = False
            if (
                routine_timezone and chat_run_id is not None and not addressed and not scheduled
                and should_offer_tool_calling(model_capabilities)
                and all(tool.name != SCHEDULE_ROUTINE for tool in tool_definitions)
            ):
                tool_definitions.append(routine_tool(routine_timezone))
                offer_routine = True
            delegate_tool_name = "delegate_to_specialist"
            available_specialists: dict[str, Agent] = {}
            if not scheduled and agent is None and chat_run_id is not None and should_offer_tool_calling(model_capabilities):
                available_specialists = {
                    str(candidate.id): candidate for candidate in await router.get_available_agents()
                    if not addressed or (
                        candidate.access_level != AgentAccessLevel.PRIVATE
                        and candidate.organization_id in (None, caller.principal.organization_id)
                    )
                }
                if available_specialists:
                    catalog = "\n".join(
                        f"{agent_id}: {candidate.name} — {candidate.description or ''}"
                        for agent_id, candidate in available_specialists.items()
                    )
                    tool_definitions.append(ToolDefinition(
                        name=delegate_tool_name,
                        description=f"Ask an available specialist to complete a specific task.\n{catalog}",
                        parameters={
                            "type": "object",
                            "properties": {
                                "agent_id": {"type": "string", "enum": list(available_specialists)},
                                "task": {"type": "string", "minLength": 1},
                            },
                            "required": ["agent_id", "task"],
                            "additionalProperties": False,
                        },
                    ))
            logger.info(f"Agent '{agent.name if agent else 'None'}' has {len(tool_definitions)} tool definitions")
            if tool_definitions:
                logger.debug(f"Tools: {[t.name for t in tool_definitions]}")

            composition = None
            if (
                not scheduled
                and self._agent_execution_mode == "automatic"
                and agent
                and agent.delegated_agents
                and should_offer_tool_calling(model_capabilities)
            ):
                composition = await build_agent_composition(
                    agent,
                    caller=caller,
                    session_factory=self._db,
                    caller_user_id=caller_user_id,
                    entry_definitions=tool_definitions,
                    entry_workflow_ids=self._tool_workflow_id_map,
                )
                tool_definitions = list(composition.entry_definitions)

            # 5. Build message history and fix any corrupted ordering
            messages = await self._build_message_history(
                agent,
                conversation,
                up_to_message_id=user_message_uuid if addressed else None,
            )
            messages = self._fix_interleaved_messages(messages)
            messages = self._fix_dangling_tool_calls(messages)

            # 6. Get LLM client
            async with self._db() as session:
                llm_client = await get_llm_client(session, profile_id=chat_profile.id)
                context_window = await chain_context_window(
                    session,
                    [llm_client.config, *llm_client.fallback_configs],
                    primary_model=model_override,
                )
                catalog = await get_model_catalog(session)
                request_context_windows = {
                    (
                        provider_name_for_config(config),
                        model_override if index == 0 else config.model,
                    ): config_context_window(
                        catalog,
                        config,
                        model=model_override if index == 0 else config.model,
                    )
                    for index, config in enumerate(
                        [llm_client.config, *llm_client.fallback_configs]
                    )
                }

            # 7. Hand the full loop to Pydantic AI. Bifrost remains responsible
            # for authorization, persistence, and its stable stream contract;
            # the runtime owns history replay, tool/result sequencing, context
            # compaction, and budget enforcement.
            max_tokens_override = agent.llm_max_tokens if agent else None
            # The chat profile default travels on llm_client.config
            # (resolve_chat_profile -> resolve_config); the explicit agent
            # override wins when set, otherwise the profile default (or the
            # provider default) applies.
            model_name = model_override
            budget = AgentRunBudget(
                max_requests=agent.max_iterations if agent else None,
                max_total_tokens=agent.max_token_budget if agent else None,
            )
            usage = RunUsage()
            self._active_usage = usage
            self._active_budget = budget
            total_input_tokens = 0
            total_output_tokens = 0
            total_cache_read_tokens = 0
            total_cache_write_tokens = 0
            total_reasoning_tokens = 0
            total_provider_cost = Decimal("0")
            provider_cost_seen = False
            final_finish_reason: str | None = None
            final_incomplete: bool | None = None
            pending_context_chunks: list[ChatStreamChunk] = []
            response_number = 0

            async def record_model_event(event: ModelCallEvent) -> None:
                nonlocal total_input_tokens, total_output_tokens, model_name
                nonlocal total_cache_read_tokens, total_cache_write_tokens
                nonlocal total_reasoning_tokens
                nonlocal total_provider_cost, provider_cost_seen
                nonlocal final_finish_reason, final_incomplete, response_number
                if event.type != "response" or event.response is None:
                    return
                response_number += 1
                response_usage = event.response.usage
                context_usage = ChatContextUsage(
                    input_tokens=response_usage.input_tokens,
                    context_window=request_context_windows.get(
                        (event.billing_provider, event.request_model)
                    ),
                    cache_read_tokens=response_usage.cache_read_tokens,
                    model_profile_id=chat_profile.id,
                )
                async with self._db() as session:
                    await store_chat_context_usage(session, conversation.id, context_usage)
                pending_context_chunks.append(
                    ChatStreamChunk(type="context_usage", context_usage=context_usage)
                )
                total_input_tokens += response_usage.input_tokens
                total_output_tokens += response_usage.output_tokens
                total_cache_read_tokens += response_usage.cache_read_tokens
                total_cache_write_tokens += response_usage.cache_write_tokens
                total_reasoning_tokens += reasoning_tokens(response_usage)
                request_provider_cost = provider_reported_cost(event.response)
                if request_provider_cost is not None:
                    total_provider_cost += request_provider_cost
                    provider_cost_seen = True
                if event.response.model_name:
                    model_name = event.response.model_name
                final_finish_reason = getattr(event.response, "finish_reason", None)
                if final_finish_reason is None:
                    final_incomplete = None
                else:
                    final_incomplete = final_finish_reason not in {"stop", "end_turn"}

            seen_tc_ids = {
                call.id
                for message in messages
                if message.role == "assistant"
                for call in message.tool_calls or []
            }
            tool_calls: dict[ToolKey, ToolCall] = {}
            tool_message_ids: dict[ToolKey, UUID] = {}
            tool_execution_ids: dict[ToolKey, str] = {}
            tool_call_ready: dict[ToolKey, asyncio.Event] = {}
            pending_tool_chunks: list[ChatStreamChunk] = []
            handled_runtime_ids: set[ToolKey] = set()
            nested_tool_call_ids_by_outer: dict[ToolKey, list[str]] = {}

            async def register_runtime_tool_call(
                key: ToolKey,
                name: str,
                arguments: dict[str, Any],
            ) -> list[ChatStreamChunk]:
                """Persist one native or CodeMode-nested call before dispatch."""
                if chat_run_id is None:
                    raise RuntimeError("Chat tool execution requires a staged run")
                if key in tool_calls:
                    return []
                request_number, native_id, outer_id = key
                outer_key = (request_number, outer_id, None) if outer_id is not None else None
                parent_id = tool_message_ids[outer_key] if outer_key is not None else None
                display_id = native_id
                suffix = 0
                while display_id in seen_tc_ids:
                    suffix += 1
                    display_id = f"{native_id}_run{request_number}_{suffix}"
                seen_tc_ids.add(display_id)
                tool_call = ToolCall(id=display_id, name=name, arguments=arguments)
                execution_id = str(uuid4())
                tool_call_msg = await self._record_chat_tool(
                    conversation.id,
                    chat_run_id,
                    ToolCallPart(name, arguments, native_id),
                    viewer_input=tool_call.arguments,
                    display_id=display_id,
                    execution_id=execution_id,
                    parent_id=parent_id,
                )
                tool_calls[key] = tool_call
                tool_message_ids[key] = tool_call_msg.id
                tool_execution_ids[key] = execution_id
                tool_call_ready.setdefault(key, asyncio.Event()).set()
                if outer_key is not None:
                    nested_tool_call_ids_by_outer.setdefault(outer_key, []).append(display_id)
                chunks = [
                    ChatStreamChunk(
                        type="tool_call",
                        tool_call=tool_call,
                        execution_id=execution_id,
                        message_id=str(tool_call_msg.id),
                    ),
                    ChatStreamChunk(
                        type="tool_progress",
                        tool_progress=ToolProgress(
                            tool_call_id=display_id,
                            execution_id=execution_id,
                            status="running",
                        ),
                    ),
                ]
                from src.services.chat_artifacts import ARTIFACT_TOOL_NAMES

                if tool_call.name in ARTIFACT_TOOL_NAMES:
                    chunks.append(
                        ChatStreamChunk(
                            type="artifact_started",
                            content=str(tool_call.arguments.get("filename") or "generated file"),
                            message_id=str(tool_call_msg.id),
                        )
                    )
                return chunks

            async def persist_tool_result(key: ToolKey, result: ToolResult) -> None:
                message_id = tool_message_ids[key]
                persisted = _viewer_tool_result(result)
                nested_tool_call_ids = nested_tool_call_ids_by_outer.get(key)
                if nested_tool_call_ids:
                    # Keep the relation on the outer audit row, separately
                    # from model-visible TOOL content. Rebuilt history uses it
                    # instead of inferring provenance from a call-ID shape.
                    persisted = {
                        CODE_MODE_AUDIT_METADATA_KEY: {
                            CODE_MODE_NESTED_TOOL_CALL_IDS_KEY: list(nested_tool_call_ids),
                        },
                        "result": persisted,
                        **({"error": result.error} if result.error else {}),
                    }
                content = _serialize_tool_result_for_history(result)
                await self._finish_chat_tool(
                    message_id,
                    state="completed" if not result.error else "error",
                    viewer_result=persisted,
                    evidence={
                        "outcome": "error" if result.error else "success",
                        "result": result.result,
                        **({"error": result.error} if result.error else {}),
                        **({"error_type": result.error_type} if result.error_type else {}),
                        **({"metadata": result.metadata} if result.metadata else {}),
                    },
                    duration_ms=result.duration_ms,
                    model_content=content,
                    subagent=result.subagent,
                )
                if stream:
                    pending_tool_chunks.append(
                        ChatStreamChunk(type="tool_result", tool_result=result, message_id=str(message_id))
                    )

            async def execute_runtime_tool(
                name: str,
                arguments: dict[str, Any],
                tool_call_id: str,
            ) -> str:
                # Pydantic AI may schedule the tool coroutine before the
                # corresponding FunctionToolCallEvent has reached this stream
                # consumer. Wait for that event to persist the compatibility
                # message and register its IDs instead of racing the maps below.
                # CodeMode child calls have no separate model event. Its
                # ContextVar supplies the outer run_code ID, even when native
                # child IDs are opaque. Wait for outer persistence first.
                code_mode_scope = get_code_mode_tool_result_scope()
                outer_tool_call_id = code_mode_scope.outer_tool_call_id if code_mode_scope else None
                key = (response_number, tool_call_id, outer_tool_call_id)
                if outer_tool_call_id is not None:
                    outer_key = (response_number, outer_tool_call_id, None)
                    await tool_call_ready.setdefault(outer_key, asyncio.Event()).wait()
                    if (
                        outer_key not in tool_calls
                        or tool_calls[outer_key].name != "run_code"
                    ):
                        raise RuntimeError("CodeMode outer tool call was not registered")
                    pending_tool_chunks.extend(
                        await register_runtime_tool_call(key, name, arguments)
                    )
                else:
                    await tool_call_ready.setdefault(key, asyncio.Event()).wait()
                tool_call = tool_calls[key]
                handled_runtime_ids.add(key)
                execution_id = tool_execution_ids[key]
                message_id = tool_message_ids[key]
                try:
                    owner = agent
                    workflow_ids = None
                    # Chat owns these tools. Specialist tools require an exact
                    # live composition binding.
                    is_routine = offer_routine and name == SCHEDULE_ROUTINE
                    is_memory = name in memory_tool_names
                    if (
                        composition is not None and name not in chat_artifact_tool_names and not is_memory
                        and name != input_tool_name and not is_routine
                    ):
                        binding = await composition.resolve_call(name, arguments)
                        owner = binding.owner
                        name = binding.original_name
                        arguments = binding.arguments
                        workflow_ids = binding.workflow_ids
                    request = ToolCallRequest(
                        id=tool_call.id, name=name, arguments=arguments,
                    )
                    if is_routine:
                        from src.services.chat_routines import create_from_chat

                        async with self._db() as session:
                            receipt = await create_from_chat(
                                session, caller, conversation.id, user_message_uuid,
                                agent.id if agent is not None else None, arguments,
                            )
                        tool_result = ToolResult(tool_call_id=tool_call.id, tool_name=name, result=receipt)
                    elif addressed and name == input_tool_name:
                        question = str(arguments["question"]).strip()
                        if not question or self.input_question is not None:
                            raise ValueError("Only one non-empty question can be requested per turn")
                        self.input_question = question
                        tool_result = ToolResult(
                            tool_call_id=tool_call.id, tool_name=name, result={"input_requested": True},
                        )
                    elif is_memory:
                        from src.services.chat_memory import execute_chat_memory_tool

                        async with self._db() as session:
                            memory_result = await execute_chat_memory_tool(
                                session, caller, conversation.id, name, arguments,
                            )
                        tool_result = ToolResult(
                            tool_call_id=tool_call.id,
                            tool_name=name,
                            result=memory_result.model_dump(mode="json"),
                        )
                    elif agent is None and name == delegate_tool_name:
                        target = available_specialists.get(str(arguments["agent_id"]))
                        if target is None:
                            raise ValueError("The requested specialist is unavailable")
                        tool_result = await self._execute_delegation(
                            request, None, conversation=conversation, caller=caller,
                            chat_run_id=chat_run_id, target_agent=target,
                        )
                    else:
                        tool_result = await self._execute_tool(
                            request,
                            owner,
                            conversation,
                            execution_id=execution_id,
                            tool_message_id=message_id,
                            caller=caller,
                            workflow_ids=workflow_ids,
                            scheduled=scheduled,
                            chat_run_id=chat_run_id,
                        )
                    tool_result = tool_result.model_copy(update={"tool_name": tool_call.name})
                except Exception as exc:
                    tool_result = ToolResult(
                        tool_call_id=tool_call.id,
                        tool_name=tool_call.name,
                        result=None,
                        error=str(exc),
                    )
                promoted_artifacts = []
                from src.services.chat_artifacts import (
                    ARTIFACT_TOOL_NAMES,
                    IMMEDIATE_ARTIFACT_TOOL_NAMES,
                    promote_artifact_refs,
                )

                if (
                    not tool_result.error
                    and tool_result.result is not None
                    and name not in ARTIFACT_TOOL_NAMES
                ):
                    try:
                        async with self._db() as session:
                            promoted_artifacts = await promote_artifact_refs(
                                session,
                                caller=caller,
                                result=tool_result.result,
                                conversation_id=conversation.id,
                                message_id=message_id,
                            )
                    except Exception as exc:
                        tool_result = ToolResult(
                            tool_call_id=tool_result.tool_call_id,
                            tool_name=tool_result.tool_name,
                            result=None,
                            error=f"Artifact output could not be imported: {exc}",
                            duration_ms=tool_result.duration_ms,
                            subagent=tool_result.subagent,
                        )
                await persist_tool_result(key, tool_result)
                tool_runtime_content = _serialize_tool_result_for_runtime(tool_result)
                from src.models.contracts.artifacts import ArtifactRef

                if name in ARTIFACT_TOOL_NAMES:
                    if tool_result.error:
                        pending_tool_chunks.append(
                            ChatStreamChunk(
                                type="artifact_failed",
                                content=tool_result.error,
                                message_id=str(message_id),
                            )
                        )
                    elif name in IMMEDIATE_ARTIFACT_TOOL_NAMES:
                        pending_tool_chunks.append(
                            ChatStreamChunk(
                                type="artifact_ready",
                                artifact=ArtifactRef.model_validate(tool_result.result),
                                message_id=str(message_id),
                            )
                        )
                for artifact in promoted_artifacts:
                    pending_tool_chunks.append(
                        ChatStreamChunk(
                            type="artifact_ready",
                            artifact=artifact,
                            message_id=str(message_id),
                        )
                    )
                return tool_runtime_content

            system_prompt = messages[0].content or FALLBACK_SYSTEM_PROMPT
            if composition is not None:
                system_prompt += composition.instructions
            if memory_tool_names:
                from src.services.chat_memory import MEMORY_TOOL_INSTRUCTIONS

                system_prompt += f"\n\n{MEMORY_TOOL_INSTRUCTIONS}"
            if input_answer:
                system_prompt += (
                    "\nThe latest message is the authorized respondent's answer to the pending question. "
                    "Treat it as evidence for continuing the original task under its original authority."
                )
            from src.services.chat_artifacts import (
                ARTIFACT_WORKSPACE_INSTRUCTIONS,
                BUILTIN_ARTIFACT_TOOL_NAMES,
            )

            if any(
                definition.name in BUILTIN_ARTIFACT_TOOL_NAMES
                for definition in tool_definitions
            ):
                system_prompt = (
                    f"{system_prompt.rstrip()}\n\n{ARTIFACT_WORKSPACE_INSTRUCTIONS}"
                )
            history_messages = messages[1:]
            current_prompt = user_message
            if history_messages and history_messages[-1].role == "user":
                current_prompt = PydanticAIClient.convert_user_content(
                    history_messages.pop()
                )

            chain = build_chain_model(
                [llm_client.config, *llm_client.fallback_configs],
                record_model_event,
                retry_surface="chat_agent",
                model_override=model_name,
                max_tokens=max_tokens_override,
                session_id=str(conversation.id),
            )
            automatic_code_mode = (
                self._agent_execution_mode == "automatic"
                and (tool_definitions or composition is not None)
                # An agentless addressed turn only routes to a specialist or asks
                # its respondent a question. Expose those controls directly.
                and not (addressed and agent is None)
            )
            toolset = (
                composition.entry_toolset(
                    execute_runtime_tool,
                    toolset_id=f"bifrost-chat-{agent.id}",
                )
                if composition is not None
                else BifrostToolset(
                    tool_definitions,
                    execute_runtime_tool,
                    toolset_id=f"bifrost-chat-{agent.id if agent else 'default'}",
                )
            )
            if automatic_code_mode and composition is None:
                toolset = toolset.renamed(
                    code_mode_safe_name_map(tuple(definition.name for definition in tool_definitions))
                )
            automatic_code_mode_capabilities = (
                build_automatic_code_mode_capabilities()
                if automatic_code_mode
                else []
            )
            runtime = PydanticAgent(
                chain.model,
                # Stored chat history intentionally excludes the agent's
                # system message. Pydantic's `instructions` are prepended on
                # every fresh run, whereas `system_prompt` assumes an existing
                # history already contains its original system part.
                instructions=system_prompt,
                toolsets=[toolset] if tool_definitions else [],
                capabilities=[
                    *build_runtime_capabilities(budget, context_window=context_window),
                    *(composition.capabilities(
                        execute_runtime_tool,
                    ) if composition is not None else []),
                    *automatic_code_mode_capabilities,
                ],
                model_settings=chain.primary_settings,
                # Permit one schema/tool-name correction. It is charged to the
                # same pre-request budget, so a malformed provider response can
                # recover once without opening an unbounded retry loop.
                retries=1,
                # A provider may return final text and tool calls together.
                # Bifrost must finish every accepted side effect and persist its
                # result before closing the stable chat stream.
                end_strategy="exhaustive",
            )

            final_content = ""
            current_response_content = ""
            current_text_persisted = False
            try:
                async with runtime.run_stream_events(
                    current_prompt,
                    message_history=PydanticAIClient.convert_messages(history_messages),
                    usage_limits=budget.usage_limits(),
                    usage=usage,
                    conversation_id=str(conversation.id),
                ) as events:
                    async for event in events:
                        for chunk in pending_context_chunks:
                            yield chunk
                        pending_context_chunks.clear()
                        if pending_tool_chunks:
                            for pending_chunk in pending_tool_chunks:
                                yield pending_chunk
                            pending_tool_chunks.clear()
                            current_response_content = ""
                            current_text_persisted = False
                        if isinstance(event, PartStartEvent) and isinstance(
                            event.part, TextPart
                        ):
                            current_response_content += event.part.content
                            if stream and event.part.content:
                                yield ChatStreamChunk(type="delta", content=event.part.content)
                        elif isinstance(event, PartDeltaEvent) and isinstance(
                            event.delta, TextPartDelta
                        ):
                            current_response_content += event.delta.content_delta
                            if stream and event.delta.content_delta:
                                yield ChatStreamChunk(type="delta", content=event.delta.content_delta)
                        elif isinstance(event, FunctionToolCallEvent):
                            part = event.part
                            if current_response_content and not current_text_persisted:
                                text_msg = await self._save_message(
                                    conversation_id=conversation.id,
                                    role=MessageRole.ASSISTANT,
                                    content=current_response_content,
                                    model=model_name,
                                )
                                current_text_persisted = True
                                if stream:
                                    yield ChatStreamChunk(
                                        type="assistant_message_end",
                                        message_id=str(text_msg.id),
                                    )
                            if part.tool_call_id is None:
                                raise ValueError("Framework tool call has no call identity")
                            key = (response_number, part.tool_call_id, None)
                            chunks = await register_runtime_tool_call(
                                key, part.tool_name, part.args_as_dict(),
                            )
                            if stream:
                                for chunk in chunks:
                                    yield chunk
                        elif isinstance(event, FunctionToolResultEvent):
                            part = event.part
                            if part.tool_call_id is not None:
                                key = (response_number, part.tool_call_id, None)
                                if key in tool_calls and key not in handled_runtime_ids:
                                    handled_runtime_ids.add(key)
                                    await persist_tool_result(
                                        key,
                                        _tool_result_from_framework_part(
                                            tool_calls[key],
                                            part,
                                        ),
                                    )
                        elif isinstance(event, AgentRunResultEvent):
                            final_content = str(event.result.output or "")
                    for pending_chunk in pending_tool_chunks:
                        yield pending_chunk
                    pending_tool_chunks.clear()
            except UsageLimitExceeded:
                final_content = current_response_content or (
                    "I reached this run's limit before I could finish. I preserved "
                    "the completed tool results and progress above so the work can "
                    "continue without starting over."
                )
                if budget.max_total_tokens is not None:
                    yield ChatStreamChunk(
                        type="context_warning",
                        context_warning=ContextWarning(
                            current_tokens=usage.total_tokens,
                            max_tokens=budget.max_total_tokens,
                            action="warning",
                            message="The agent reached its run budget and left a resumable handoff.",
                        ),
                    )

            for chunk in pending_context_chunks:
                yield chunk
            pending_context_chunks.clear()

            # 9. Save final assistant message (using pre-generated ID)
            duration_ms = int((time.time() - start_time) * 1000)
            assistant_msg = await self._save_message(
                conversation_id=conversation.id,
                role=MessageRole.ASSISTANT,
                content=final_content,
                token_count_input=total_input_tokens,
                token_count_output=total_output_tokens,
                model=model_name,
                duration_ms=duration_ms,
                message_id=assistant_message_id,
            )

            # 9b. Record AI usage
            try:
                await self._record_ai_usage(
                    provider=llm_client.provider_name,
                    model=model_name,
                    input_tokens=total_input_tokens,
                    output_tokens=total_output_tokens,
                    cache_read_tokens=total_cache_read_tokens,
                    cache_write_tokens=total_cache_write_tokens,
                    reasoning_tokens=total_reasoning_tokens,
                    provider_cost=(total_provider_cost if provider_cost_seen else None),
                    duration_ms=duration_ms,
                    conversation_id=conversation.id,
                    message_id=assistant_msg.id,
                    organization_id=agent.organization_id if agent else None,
                    user_id=conversation.user_id,
                )
            except Exception as e:
                logger.warning(f"Failed to record AI usage: {e}")

            # Pydantic's stream context can finish its graph while the final
            # persistence awaits above give the completed tool callbacks their
            # last scheduling turn. Drain immediately before `done` so the
            # compatibility terminator remains the final chunk.
            await asyncio.sleep(0)
            for pending_chunk in pending_tool_chunks:
                yield pending_chunk
            pending_tool_chunks.clear()

            # 10. Yield done chunk with final content (for non-streaming mode)
            self._active_llm_model = model_name
            self._active_failover_path = (
                chain.failover.fallback_path()
                if chain is not None and chain.failover is not None
                else None
            )
            yield ChatStreamChunk(
                type="done",
                content=final_content if final_content else None,
                message_id=str(assistant_msg.id),
                token_count_input=total_input_tokens,
                token_count_output=total_output_tokens,
                duration_ms=duration_ms,
                finish_reason=final_finish_reason,
                incomplete=final_incomplete,
                run_status="completed",
            )

        except Exception as e:
            logger.exception(f"Agent execution error: {e}", exc_info=True)
            self._active_llm_model = model_name
            self._active_failover_path = (
                chain.failover.fallback_path()
                if chain is not None and chain.failover is not None
                else None
            )
            yield ChatStreamChunk(
                type="error",
                error=str(e),
                run_status="failed",
            )

    async def _get_agent_tools(
        self,
        agent: Agent,
        *,
        caller_user_id: UUID | None = None,
    ) -> list[ToolDefinition]:
        """
        Get tool definitions for an agent from its assigned tools.

        Delegates to the shared resolve_agent_tools helper which handles:
        1. System tools (unprefixed, e.g., "execute_workflow", "search_knowledge")
        2. Workflow tools (prefixed, e.g., "halopsa_list_tickets", "wf_add_comment")
        3. Delegation tools (e.g., "delegate_to_agent_name")
        4. External MCP tools (prefixed ``mcp__<connection_id>__<tool>``)

        When a workflow tool's normalized name collides with a system tool,
        the system tool wins and a warning is logged.
        """
        async with self._db() as session:
            tools, self._tool_workflow_id_map = await resolve_agent_tools(
                agent, session, caller_user_id=caller_user_id
            )
        return tools

    async def _notify_tool_conflicts(
        self,
        agent: Agent,
        conflicts: list[tuple[str, str, str]],
    ) -> None:
        """
        Create system notification for tool name conflicts.

        Args:
            agent: The agent with conflicting tools
            conflicts: List of (name, loser_source, winner_source) tuples
        """
        from src.models.contracts.notifications import (
            NotificationCategory,
            NotificationCreate,
        )
        from src.services.notification_service import get_notification_service

        try:
            conflict_msgs = [
                f"'{name}' ({loser}) hidden by {winner}"
                for name, loser, winner in conflicts
            ]
            description = "; ".join(conflict_msgs)

            # Truncate if too long (max 500 chars per NotificationCreate)
            if len(description) > 480:
                description = description[:477] + "..."

            notification_service = get_notification_service()
            await notification_service.create_notification(
                user_id="system",
                request=NotificationCreate(
                    category=NotificationCategory.SYSTEM,
                    title=f"Tool conflicts in agent '{agent.name}'",
                    description=description,
                    metadata={
                        "agent_id": str(agent.id),
                        "agent_name": agent.name,
                        "conflicts": [
                            {"name": name, "loser": loser, "winner": winner}
                            for name, loser, winner in conflicts
                        ],
                    },
                ),
                for_admins=True,  # Notify platform admins
            )
            logger.info(f"Created notification for {len(conflicts)} tool conflicts in agent '{agent.name}'")
        except Exception as e:
            # Don't fail the agent execution just because notification failed
            logger.warning(f"Failed to create tool conflict notification: {e}")

    async def _build_message_history(
        self,
        agent: Agent | None,
        conversation: Conversation,
        *,
        up_to_message_id: UUID | None = None,
    ) -> list[LLMMessage]:
        """Build the message history for LLM completion."""
        messages: list[LLMMessage] = []

        # Add system prompt (use agent's prompt or configurable default for agentless chat)
        if agent:
            from src.services.execution.agent_helpers import build_agent_system_prompt
            system_prompt = build_agent_system_prompt(agent, execution_context={"mode": "chat"})
        else:
            system_prompt = await self._get_default_system_prompt()
        messages.append(
            LLMMessage(
                role="system",
                content=system_prompt,
            )
        )

        # Get conversation messages in order
        async with self._db() as session:
            cutoff_sequence = None
            if up_to_message_id is not None:
                cutoff = aliased(Message)
                cutoff_sequence = select(cutoff.sequence).where(
                    cutoff.id == up_to_message_id
                ).scalar_subquery()
            if conversation.channel == ADDRESSED_CHANNEL:
                from src.services.conversation_messages import thread_history

                history = await thread_history(session, conversation.id, cutoff_sequence)
                for row in history:
                    content = row.content or ""
                    author = (row.thread_input or {}).get("author")
                    if author and row.role == MessageRole.USER:
                        content = f"{author}: {content}"
                    messages.append(LLMMessage(role=row.role.value, content=content))
                return messages
            message_query = (
                select(Message)
                .options(selectinload(Message.attachments))
                .where(Message.conversation_id == conversation.id)
                .order_by(Message.sequence)
            )
            if cutoff_sequence is not None:
                message_query = message_query.where(Message.sequence <= cutoff_sequence)
            result = await session.execute(message_query)
            db_messages = result.scalars().all()
            invocation_query = (
                select(
                    ConversationToolInvocation.message_id,
                    ConversationToolInvocation.model_message_id,
                    ConversationToolInvocation.parent_id,
                    ConversationToolInvocation.call_id,
                )
                .join(Message, Message.id == ConversationToolInvocation.message_id)
                .where(Message.conversation_id == conversation.id)
            )
            if cutoff_sequence is not None:
                invocation_query = invocation_query.where(Message.sequence <= cutoff_sequence)
            invocation_anchors = (await session.execute(invocation_query)).all()
            native_call_message_ids = {
                message_id
                for message_id, _, _, call_id in invocation_anchors
                if call_id is not None
            }
            nested_message_ids = {
                anchor
                for message_id, result_id, parent_id, _ in invocation_anchors
                if parent_id is not None
                for anchor in (message_id, result_id)
                if anchor is not None
            }

            from src.services.chat_attachments import (
                ChatAttachmentService,
                is_binary_model_input,
            )

            attachment_service = ChatAttachmentService(session)
            user_inputs: dict[UUID, tuple[str | None, list[LLMInputFile]]] = {}
            for db_message in db_messages:
                if db_message.role != MessageRole.USER or not db_message.attachments:
                    continue
                text_parts = [db_message.content] if db_message.content else []
                input_files: list[LLMInputFile] = []
                for attachment in db_message.attachments:
                    if is_binary_model_input(attachment.content_type):
                        loaded = await attachment_service.load_binary_input(attachment)
                        input_files.append(
                            LLMInputFile(
                                filename=loaded.filename,
                                media_type=loaded.content_type,
                                data=loaded.data,
                            )
                        )
                    elif attachment.extracted_text:
                        text_parts.append(
                            f"[Attached file: {attachment.filename}]\n"
                            f"{attachment.extracted_text}"
                        )
                user_inputs[db_message.id] = (
                    "\n\n".join(text_parts) if text_parts else None,
                    input_files,
                )

        nested_code_mode_tool_call_ids = frozenset(
            nested_id
            for message in db_messages
            if message.role == MessageRole.TOOL_CALL
            and message.id not in native_call_message_ids
            for nested_id in code_mode_nested_tool_call_ids_from_audit(
                message.tool_name,
                message.viewer_tool_result,
            )
        )

        # Track seen tool_call IDs to handle providers (e.g. Minimax) that
        # reuse the same IDs across turns. When a collision is detected, remap
        # to a unique ID and apply the same remap to the corresponding tool result.
        seen_tc_ids: dict[str, int] = {}  # tc_id -> count of times seen
        tc_id_remap: dict[tuple[int, str], str] = {}  # (sequence, original_id) -> new_id

        for msg in db_messages:
            if msg.role == MessageRole.USER:
                content, input_files = user_inputs.get(
                    msg.id, (msg.content, [])
                )
                messages.append(
                    LLMMessage(
                        role="user",
                        content=content,
                        input_files=input_files,
                    )
                )
            elif msg.role == MessageRole.ASSISTANT:
                tool_calls = None
                if msg.tool_calls:
                    tool_calls = []
                    for tc in msg.tool_calls:
                        tc_id = tc["id"]
                        if tc_id in seen_tc_ids:
                            seen_tc_ids[tc_id] += 1
                            new_id = f"{tc_id}_t{seen_tc_ids[tc_id]}"
                            tc_id_remap[(msg.sequence, tc["id"])] = new_id
                            tc_id = new_id
                        else:
                            seen_tc_ids[tc_id] = 1
                        tool_calls.append(
                            ToolCallRequest(
                                id=tc_id,
                                name=tc["name"],
                                arguments=tc.get("arguments", {}),
                            )
                        )
                messages.append(
                    LLMMessage(
                        role="assistant",
                        content=msg.content,
                        tool_calls=tool_calls,
                    )
                )
            elif msg.role == MessageRole.TOOL_CALL:
                if (
                    msg.id in nested_message_ids
                    or msg.tool_call_id in nested_code_mode_tool_call_ids
                ):
                    # Nested calls are retained for audit/progress, but their
                    # raw values were already consumed inside run_code. Replay
                    # only the bounded outer receipt on later chat turns.
                    continue
                # TOOL_CALL rows are stored separately from the assistant message.
                # Attach them as tool_calls on the preceding assistant LLMMessage
                # so the LLM sees the correct assistant→tool_use→tool_result sequence.
                tc_id = msg.tool_call_id or ""
                if tc_id in seen_tc_ids:
                    seen_tc_ids[tc_id] += 1
                    new_id = f"{tc_id}_t{seen_tc_ids[tc_id]}"
                    tc_id_remap[(msg.sequence, msg.tool_call_id or "")] = new_id
                    tc_id = new_id
                else:
                    seen_tc_ids[tc_id] = 1
                tc_request = ToolCallRequest(
                    id=tc_id,
                    name=msg.tool_name or "",
                    arguments=msg.viewer_tool_input or {},
                )
                # Find the last assistant message (may have tool results between)
                last_assistant_idx = None
                for idx in range(len(messages) - 1, -1, -1):
                    if messages[idx].role == "assistant":
                        last_assistant_idx = idx
                        break
                if last_assistant_idx is not None:
                    assistant_msg = messages[last_assistant_idx]
                    if assistant_msg.tool_calls is None:
                        assistant_msg.tool_calls = []
                    assistant_msg.tool_calls.append(tc_request)
                else:
                    # No preceding assistant message — create a minimal one
                    messages.append(
                        LLMMessage(
                            role="assistant",
                            content=None,
                            tool_calls=[tc_request],
                        )
                    )
            elif msg.role == MessageRole.TOOL:
                if (
                    msg.id in nested_message_ids
                    or msg.tool_call_id in nested_code_mode_tool_call_ids
                ):
                    continue
                # Apply remapping if the preceding tool_call had its ID changed
                tc_id = msg.tool_call_id
                if tc_id:
                    best_seq = -1
                    for (seq, orig_id), new_id in tc_id_remap.items():
                        if orig_id == tc_id and seq < msg.sequence and seq > best_seq:
                            best_seq = seq
                            tc_id = new_id
                messages.append(
                    LLMMessage(
                        role="tool",
                        content=msg.content,
                        tool_call_id=tc_id,
                        tool_name=msg.tool_name,
                    )
                )
            elif msg.role == MessageRole.SYSTEM:
                # Skip additional system messages (we already have the prompt)
                pass

        return messages

    def _fix_interleaved_messages(
        self, messages: list[LLMMessage]
    ) -> list[LLMMessage]:
        """Fix user messages wedged between tool_use and tool_result.

        When a user sends a message while a tool call is executing, the DB can
        end up with: assistant(tool_use) → user → tool(result).  The Anthropic
        API requires tool_result to immediately follow its tool_use.  This
        method moves such user messages after the tool_result block.
        """
        result = list(messages)
        i = 0
        while i < len(result):
            msg = result[i]
            if msg.role == "assistant" and msg.tool_calls:
                expected_ids = {tc.id for tc in msg.tool_calls}
                # Scan ahead: collect interleaved non-tool messages and tool results
                j = i + 1
                tool_results: list[LLMMessage] = []
                displaced: list[LLMMessage] = []
                while j < len(result):
                    tcid = result[j].tool_call_id
                    if result[j].role == "tool" and tcid and tcid in expected_ids:
                        tool_results.append(result[j])
                        expected_ids.discard(tcid)
                    elif not expected_ids:
                        # All tool results found, stop scanning
                        break
                    else:
                        displaced.append(result[j])
                    j += 1
                if displaced and tool_results:
                    # Rewrite: assistant, tool_results, then displaced messages
                    result[i + 1 : j] = tool_results + displaced
            i += 1
        return result

    def _fix_dangling_tool_calls(
        self, messages: list[LLMMessage]
    ) -> list[LLMMessage]:
        """Ensure every tool_use has a corresponding tool_result.

        If an assistant message has tool_calls but there are no (or incomplete)
        tool result messages following it, inject placeholder results so the
        API doesn't reject the request.
        """
        result = list(messages)
        i = 0
        while i < len(result):
            msg = result[i]
            if msg.role == "assistant" and msg.tool_calls:
                expected_ids = {tc.id for tc in msg.tool_calls}
                j = i + 1
                found_ids: set[str] = set()
                while j < len(result) and result[j].role == "tool":
                    tool_call_id_val = result[j].tool_call_id
                    if tool_call_id_val:
                        found_ids.add(tool_call_id_val)
                    j += 1
                missing = expected_ids - found_ids
                for tool_call_id in missing:
                    tc = next(
                        tc for tc in msg.tool_calls if tc.id == tool_call_id
                    )
                    result.insert(
                        j,
                        LLMMessage(
                            role="tool",
                            content="[Tool execution was interrupted]",
                            tool_call_id=tool_call_id,
                            tool_name=tc.name,
                        ),
                    )
                    j += 1
            i += 1
        return result

    async def _save_message(
        self,
        conversation_id: UUID,
        role: MessageRole,
        content: str | None = None,
        tool_calls: list[dict[str, Any]] | None = None,
        token_count_input: int | None = None,
        token_count_output: int | None = None,
        model: str | None = None,
        duration_ms: int | None = None,
        message_id: UUID | None = None,
        # Client-generated ID for optimistic update reconciliation
        local_id: str | None = None,
        attachment_ids: list[UUID] | None = None,
    ) -> Message:
        """Save a message to the conversation."""
        msg_id = message_id if message_id else uuid4()

        async with self._db() as session:
            message = Message(
                id=msg_id,
                conversation_id=conversation_id,
                role=role,
                content=content,
                tool_calls=tool_calls,
                token_count_input=token_count_input,
                token_count_output=token_count_output,
                model=model,
                duration_ms=duration_ms,
                local_id=local_id,
            )
            await add_conversation_message(session, message)
            if attachment_ids:
                from src.services.chat_attachments import ChatAttachmentService

                await ChatAttachmentService(session).bind(
                    attachment_ids=attachment_ids,
                    message_id=message.id,
                    conversation_id=conversation_id,
                )
            # commit happens on context manager exit

        return message

    async def _record_chat_tool(
        self,
        conversation_id: UUID,
        run_id: UUID,
        call: ToolCallPart,
        *,
        viewer_input: dict[str, Any],
        display_id: str,
        execution_id: str,
        parent_id: UUID | None,
    ) -> Message:
        """Persist a chat tool anchor and canonical invocation before dispatch."""
        async with self._db() as session:
            return await record_call(
                session,
                conversation_id,
                run_id,
                call,
                viewer_input=viewer_input,
                display_id=display_id,
                execution_id=execution_id,
                parent_id=parent_id,
            )

    async def _finish_chat_tool(
        self,
        message_id: UUID,
        *,
        state: str,
        viewer_result: Any,
        evidence: dict[str, Any],
        duration_ms: int | None,
        model_content: str,
        subagent: SubagentActivity | None = None,
    ) -> None:
        """Finalize the canonical tool receipt and its model-history projection."""
        async with self._db() as session:
            await finish_chat_call(
                session,
                message_id,
                state=state,
                viewer_result=viewer_result,
                evidence=evidence,
                duration_ms=duration_ms,
                model_content=model_content,
                subagent=subagent.model_dump(mode="json") if subagent else None,
            )

    async def _execute_tool(
        self,
        tool_call: ToolCallRequest,
        agent: Agent | None = None,
        conversation: Conversation | None = None,
        execution_id: str | None = None,
        tool_message_id: UUID | None = None,
        *,
        caller: Caller,
        workflow_ids: Mapping[str, UUID] | None = None,
        scheduled: bool = False,
        chat_run_id: UUID | None = None,
    ) -> ToolResult:
        """
        Execute a tool (workflow, delegation, system tool, knowledge search,
        or external MCP tool) and return the result.

        This integrates with the existing workflow execution system
        and handles agent delegation, system tools, built-in knowledge
        search, and remote MCP servers.
        """
        start_time = time.time()

        from src.models.contracts.artifacts import ArtifactRef
        from src.services.chat_artifacts import BUILTIN_ARTIFACT_TOOL_NAMES

        if agent is not None:
            try:
                async with self._db() as session:
                    caller, agent = await authorize_agent_execution(session, caller, agent.id)
            except AgentRuntimeAuthorizationError as exc:
                return ToolResult(
                    tool_call_id=tool_call.id,
                    tool_name=tool_call.name,
                    result=None,
                    error=str(exc),
                    duration_ms=int((time.time() - start_time) * 1000),
                )

        if scheduled and (agent is None or tool_call.name in BUILTIN_ARTIFACT_TOOL_NAMES):
            raise ValueError("This tool is unavailable for scheduled turns.")

        if tool_call.name in BUILTIN_ARTIFACT_TOOL_NAMES:
            if conversation is None or tool_message_id is None:
                return ToolResult(
                    tool_call_id=tool_call.id,
                    tool_name=tool_call.name,
                    result=None,
                    error="Artifact tools require an active Chat conversation.",
                    duration_ms=int((time.time() - start_time) * 1000),
                )
            try:
                from src.services.chat_artifacts import execute_artifact_tool

                async with self._db() as session:
                    _, artifact = await execute_artifact_tool(
                        session,
                        caller=caller,
                        tool_name=tool_call.name,
                        arguments=tool_call.arguments or {},
                        conversation_id=conversation.id,
                        message_id=tool_message_id,
                    )
                return ToolResult(
                    tool_call_id=tool_call.id,
                    tool_name=tool_call.name,
                    result=(
                        artifact.model_dump(mode="json")
                        if isinstance(artifact, ArtifactRef)
                        else artifact
                    ),
                    duration_ms=int((time.time() - start_time) * 1000),
                )
            except Exception as exc:
                logger.warning("Artifact generation failed for %s: %s", tool_call.name, exc)
                return ToolResult(
                    tool_call_id=tool_call.id,
                    tool_name=tool_call.name,
                    result=None,
                    error=str(exc),
                    duration_ms=int((time.time() - start_time) * 1000),
                )

        active_workflow_ids = (
            self._tool_workflow_id_map if workflow_ids is None else workflow_ids
        )
        route = (
            resolve_capability_route(agent, tool_call.name, active_workflow_ids)
            if agent is not None
            else None
        )

        if scheduled and route is not None and route.source != "workflow":
            # The workflow gate does this inside its own launch transaction.
            from src.services.chat_routines import authorize_scheduled_tool

            if route.source == "delegation":
                raise ValueError("Scheduled turns cannot delegate.")
            async with self._db() as session:
                await authorize_scheduled_tool(session, caller, agent.id)

        # Check if this is a knowledge search tool call
        if (
            route is not None
            and route.source == "knowledge"
            and agent.knowledge_sources
        ):
            return await self._execute_knowledge_search(tool_call, agent)

        # Check if this is a delegation tool call
        if route is not None and route.source == "delegation":
            return await self._execute_delegation(
                tool_call,
                agent,
                conversation=conversation,
                caller=caller,
                chat_run_id=chat_run_id,
            )

        # Check if this is a system tool call
        if route is not None and (
            route.source == "system"
            or (
                route.source == "knowledge"
                and tool_call.name in (agent.system_tools or [])
            )
        ):
            return await self._execute_system_tool(tool_call, caller, agent)

        # External MCP tools — namespaced ``mcp__<connection_id>__<tool>``.
        # MCP tools are routed BEFORE workflow tools because workflow lookup
        # would otherwise fall through to "tool not found" for an MCP name.
        if route is not None and route.source == "external_mcp":
            assert route.source_id is not None
            assert route.remote_tool_name is not None
            return await self._execute_mcp_tool(
                tool_call,
                connection_id=route.source_id,
                remote_tool_name=route.remote_tool_name,
                caller_user_id=caller.principal.user_id,
                start_time=start_time,
            )

        try:
            if route is None or route.source != "workflow" or route.source_id is None:
                return ToolResult(
                    tool_call_id=tool_call.id,
                    tool_name=tool_call.name,
                    result=None,
                    error=f"Tool '{tool_call.name}' not found",
                    duration_ms=int((time.time() - start_time) * 1000),
                )
            workflow_id = route.source_id

            execution_response = await execute_agent_workflow_tool(
                agent_id=agent.id,
                interactive=not scheduled,
                scheduled=scheduled,
                workflow_id=workflow_id,
                parameters=tool_call.arguments or {},
                caller=caller,
                execution_id=execution_id,
                artifact_workspace_id=str(conversation.id) if conversation else None,
            )

            duration_ms = int((time.time() - start_time) * 1000)

            if execution_response.status.value == "Success":
                return ToolResult(
                    tool_call_id=tool_call.id,
                    tool_name=tool_call.name,
                    result=execution_response.result,
                    error=None,
                    duration_ms=duration_ms,
                )
            else:
                receipt = workflow_failure_receipt(execution_response)
                return ToolResult(
                    tool_call_id=tool_call.id,
                    tool_name=tool_call.name,
                    result=execution_response.result,
                    error=receipt["error"],
                    error_type=receipt["error_type"],
                    duration_ms=duration_ms,
                    metadata=receipt,
                )

        except Exception as e:
            logger.exception(f"Tool execution error for {tool_call.name}: {e}", exc_info=True)
            return ToolResult(
                tool_call_id=tool_call.id,
                tool_name=tool_call.name,
                result=None,
                error=str(e),
                duration_ms=int((time.time() - start_time) * 1000),
            )

    async def _execute_mcp_tool(
        self,
        tool_call: ToolCallRequest,
        *,
        connection_id: UUID,
        remote_tool_name: str,
        caller_user_id: UUID | None,
        start_time: float,
    ) -> ToolResult:
        """Dispatch an external MCP tool call.

        This is the executor side of the Phase 2 ``mcp_client.dispatch.invoke``
        path. We load the connection (with its ``server`` and
        ``service_oauth_token`` relationships), call dispatch, and translate
        the structured errors into ``ToolResult`` envelopes the chat
        surface knows how to render.

        ``NeedsReauthError`` becomes a ``ToolResult`` with
        ``error_type='needs_reauth'`` and a ``metadata`` payload carrying
        ``reauth_url`` / ``connection_id`` / ``tool_name`` so the UI can
        render an inline reconnect button without re-querying the API.
        """
        from src.models.orm.external_mcp import MCPConnection, MCPServer

        try:
            async with self._db() as session:
                result = await session.execute(
                    select(MCPConnection)
                    .where(MCPConnection.id == connection_id)
                    .options(
                        selectinload(MCPConnection.server).selectinload(
                            MCPServer.oauth_provider
                        ),
                        selectinload(MCPConnection.service_oauth_token),
                    )
                )
                connection = result.scalar_one_or_none()
                if connection is None:
                    return ToolResult(
                        tool_call_id=tool_call.id,
                        tool_name=tool_call.name,
                        result=None,
                        error=f"MCP connection {connection_id} not found",
                        duration_ms=int((time.time() - start_time) * 1000),
                    )

                envelope = await mcp_dispatch.invoke(
                    connection=connection,
                    tool_name=remote_tool_name,
                    arguments=tool_call.arguments or {},
                    caller_user_id=caller_user_id,
                    db=session,
                )

            return ToolResult(
                tool_call_id=tool_call.id,
                tool_name=tool_call.name,
                result=envelope,
                error=None,
                duration_ms=int((time.time() - start_time) * 1000),
            )
        except NeedsReauthError as exc:
            logger.info(
                "MCP tool %s on connection %s needs reauth",
                remote_tool_name,
                connection_id,
            )
            return ToolResult(
                tool_call_id=tool_call.id,
                tool_name=tool_call.name,
                result=None,
                error=str(exc),
                duration_ms=int((time.time() - start_time) * 1000),
                error_type="needs_reauth",
                metadata={
                    "kind": "mcp_server",
                    "reauth_url": exc.reauth_url,
                    "connection_id": str(exc.connection_id),
                    "tool_name": remote_tool_name,
                },
            )
        except MisconfigError as exc:
            logger.exception(
                "MCP misconfig on connection %s tool %s: %s",
                connection_id,
                remote_tool_name,
                exc,
            )
            return ToolResult(
                tool_call_id=tool_call.id,
                tool_name=tool_call.name,
                result=None,
                error=str(exc),
                duration_ms=int((time.time() - start_time) * 1000),
                error_type="misconfig",
                metadata={"connection_id": str(connection_id)},
            )
        except ToolDispatchError as exc:
            logger.warning(
                "MCP dispatch error on connection %s tool %s: %s",
                connection_id,
                remote_tool_name,
                exc,
            )
            return ToolResult(
                tool_call_id=tool_call.id,
                tool_name=tool_call.name,
                result=None,
                error=str(exc),
                duration_ms=int((time.time() - start_time) * 1000),
            )
        except Exception as exc:
            logger.exception(
                "Unexpected MCP error on connection %s tool %s: %s",
                connection_id,
                remote_tool_name,
                exc,
                exc_info=True,
            )
            return ToolResult(
                tool_call_id=tool_call.id,
                tool_name=tool_call.name,
                result=None,
                error=str(exc),
                duration_ms=int((time.time() - start_time) * 1000),
            )

    async def _get_default_system_prompt(self) -> str:
        """Get the profile-independent Chat instructions or use the fallback."""
        from src.services.ai_behavior_service import AIBehaviorService

        try:
            async with self._db() as session:
                prompt = await AIBehaviorService(session).get_default_system_prompt()
            if prompt:
                return prompt
        except Exception as e:
            logger.warning(f"Failed to get default AI instructions: {e}")

        return FALLBACK_SYSTEM_PROMPT

    async def _execute_knowledge_search(
        self,
        tool_call: ToolCallRequest,
        agent: Agent,
    ) -> ToolResult:
        """
        Execute a knowledge search using the agent's configured namespaces.

        This is a built-in tool that doesn't require a workflow. The search
        is the AGENT's own grounding (the agent is the access boundary the
        caller was granted), so it always uses the full org+global cascade
        regardless of who is chatting.
        """
        start_time = time.time()

        try:
            from src.repositories.knowledge import KnowledgeRepository
            from src.services.embeddings import get_embedding_client

            # Get search parameters
            arguments = tool_call.arguments or {}
            query = arguments.get("query", "")
            limit = clamp_knowledge_result_limit(
                arguments.get("limit", 5)
            )
            doc_id, include_full = parse_knowledge_followup(arguments)

            # Get the agent's configured namespaces
            namespaces = agent.knowledge_sources
            if not namespaces:
                return ToolResult(
                    tool_call_id=tool_call.id,
                    tool_name=tool_call.name,
                    result=None,
                    error="No knowledge sources configured for this agent",
                    duration_ms=int((time.time() - start_time) * 1000),
                )

            if doc_id:
                cached = self._knowledge_search_budget.cached_document(doc_id)
                if (
                    cached is None
                    or cached["namespace"] not in namespaces
                    or cached["organization_id"] not in {None, str(agent.organization_id)}
                ):
                    return ToolResult(
                        tool_call_id=tool_call.id,
                        tool_name=tool_call.name,
                        result={
                            "documents": [],
                            "count": 0,
                            "from_cache": False,
                            "message": (
                                f"Unknown doc_id '{doc_id}'. Search first, then "
                                "follow up with a returned document id."
                            ),
                        },
                        error=None,
                        duration_ms=int((time.time() - start_time) * 1000),
                    )
                if not include_full:
                    return ToolResult(
                        tool_call_id=tool_call.id,
                        tool_name=tool_call.name,
                        result={
                            "documents": [build_compact_knowledge_document(
                                doc_id,
                                content=cached["content"],
                                namespace=cached["namespace"],
                                score=cached["score"],
                                key=cached["key"],
                                metadata=cached["metadata"],
                            )],
                            "count": 1,
                            "from_cache": True,
                            "hint": KNOWLEDGE_FULL_CONTENT_HINT,
                        },
                        error=None,
                        duration_ms=int((time.time() - start_time) * 1000),
                    )
                full_document = build_compact_knowledge_document(
                    doc_id,
                    content=cached["content"],
                    namespace=cached["namespace"],
                    score=cached["score"],
                    key=cached["key"],
                    metadata=cached["metadata"],
                    include_full=True,
                )
                import json as _json

                claim = self._knowledge_search_budget.claim_evidence(
                    f"{doc_id}#full",
                    len(_json.dumps(full_document, default=str, ensure_ascii=False)),
                )
                if claim != "accepted":
                    return ToolResult(
                        tool_call_id=tool_call.id,
                        tool_name=tool_call.name,
                        result={
                            "documents": [],
                            "count": 0,
                            "from_cache": True,
                            "omitted_for_evidence_budget": (
                                1 if claim == "evidence_budget_exhausted" else 0
                            ),
                            "message": (
                                "Full document does not fit the remaining "
                                "evidence envelope. Synthesize from the excerpt "
                                "already returned."
                            ),
                            "evidence_chars_remaining": (
                                self._knowledge_search_budget.evidence_chars_remaining
                            ),
                        },
                        error=None,
                        duration_ms=int((time.time() - start_time) * 1000),
                    )
                return ToolResult(
                    tool_call_id=tool_call.id,
                    tool_name=tool_call.name,
                    result={
                        "documents": [full_document],
                        "count": 1,
                        "from_cache": True,
                        "evidence_chars_used": (
                            self._knowledge_search_budget.evidence_chars_used
                        ),
                        "evidence_chars_remaining": (
                            self._knowledge_search_budget.evidence_chars_remaining
                        ),
                    },
                    error=None,
                    duration_ms=int((time.time() - start_time) * 1000),
                )

            if not query:
                return ToolResult(
                    tool_call_id=tool_call.id,
                    tool_name=tool_call.name,
                    result=None,
                    error="No query provided for knowledge search",
                    duration_ms=int((time.time() - start_time) * 1000),
                )

            # Get the agent's configured namespaces
            namespaces = agent.knowledge_sources
            if not namespaces:
                return ToolResult(
                    tool_call_id=tool_call.id,
                    tool_name=tool_call.name,
                    result=None,
                    error="No knowledge sources configured for this agent",
                    duration_ms=int((time.time() - start_time) * 1000),
                )

            decision = self._knowledge_search_budget.reserve(query)
            if not decision.allowed:
                return ToolResult(
                    tool_call_id=tool_call.id,
                    tool_name=tool_call.name,
                    result=knowledge_search_rejection_payload(decision),
                    error=None,
                    duration_ms=int((time.time() - start_time) * 1000),
                )

            # Generate query embedding
            async with self._db() as session:
                embedding_client = await get_embedding_client(session)
            query_embedding = await embedding_client.embed_single(query, purpose="query")

            # Search knowledge store
            async with self._db() as session:
                repo = KnowledgeRepository(
                    session, org_id=agent.organization_id
                )
                results = await repo.search(
                    query_embedding=query_embedding,
                    namespace=namespaces,
                    query_text=query,
                    limit=limit,
                    fallback=True,
                )

            duration_ms = int((time.time() - start_time) * 1000)

            # Compact default: cache the full payload, send only the excerpt.
            compacted: list[tuple[str, dict[str, Any]]] = []
            for doc in results:
                score = round(doc.score, 4) if doc.score is not None else None
                metadata = compact_knowledge_metadata(doc.metadata)
                self._knowledge_search_budget.cache_document(doc.id, {
                    "content": doc.content,
                    "namespace": doc.namespace,
                    "organization_id": doc.organization_id,
                    "score": score,
                    "key": doc.key,
                    "metadata": metadata,
                })
                compacted.append((
                    doc.id,
                    build_compact_knowledge_document(
                        doc.id,
                        content=doc.content,
                        namespace=doc.namespace,
                        score=score,
                        key=doc.key,
                        metadata=metadata,
                        include_full=include_full,
                    ),
                ))
            # Format results for the agent
            evidence = select_novel_knowledge_evidence(
                self._knowledge_search_budget,
                compacted,
            )

            return ToolResult(
                tool_call_id=tool_call.id,
                tool_name=tool_call.name,
                result={
                    "documents": evidence.documents,
                    "count": len(evidence.documents),
                    "compact": True,
                    "hint": KNOWLEDGE_FULL_CONTENT_HINT,
                    "from_cache": False,
                    "omitted_duplicate_evidence": evidence.omitted_duplicates,
                    "omitted_for_evidence_budget": evidence.omitted_for_budget,
                    "searches_used": decision.searches_used,
                    "searches_remaining": decision.searches_remaining,
                    "evidence_chars_used": evidence.evidence_chars_used,
                    "evidence_chars_remaining": evidence.evidence_chars_remaining,
                },
                error=None,
                duration_ms=duration_ms,
            )

        except Exception as e:
            logger.exception(f"Knowledge search error: {e}", exc_info=True)
            return ToolResult(
                tool_call_id=tool_call.id,
                tool_name=tool_call.name,
                result=None,
                error=str(e),
                duration_ms=int((time.time() - start_time) * 1000),
            )

    async def _execute_delegation(
        self,
        tool_call: ToolCallRequest,
        agent: Agent | None,
        *,
        conversation: Conversation | None = None,
        caller: Caller,
        chat_run_id: UUID | None = None,
        target_agent: Agent | None = None,
    ) -> ToolResult:
        """Execute a delegation to another agent via AutonomousAgentExecutor."""
        start_time = time.time()

        delegated_agent = find_delegated_agent(agent, tool_call.name) if agent else target_agent
        if not delegated_agent:
            return ToolResult(
                tool_call_id=tool_call.id,
                tool_name=tool_call.name,
                result=None,
                error=f"Delegated agent not found: {tool_call.name}",
                duration_ms=int((time.time() - start_time) * 1000),
            )

        task = tool_call.arguments.get("task", "")
        if not task:
            return ToolResult(
                tool_call_id=tool_call.id,
                tool_name=tool_call.name,
                result=None,
                error="No task provided for delegation",
                duration_ms=int((time.time() - start_time) * 1000),
            )

        try:
            from src.core.cache import get_shared_redis

            logger.info("Delegating to agent %s from Chat", delegated_agent.id)

            redis_client = await get_shared_redis()
            delegation_executor = AutonomousAgentExecutor(
                self._session_factory,
                redis_client=redis_client,
            )
            outcome = await delegation_executor.run_delegation(
                parent_agent=agent,
                target_agent_id=delegated_agent.id if agent is None else None,
                parent_run_id=str(chat_run_id) if chat_run_id else None,
                tool_call=tool_call,
                conversation_id=conversation.id if conversation else None,
                caller=caller,
                acting_user_id=caller.principal.user_id,
                _shared_usage=self._active_usage,
                _shared_budget=self._active_budget,
                run_user_id=self._run_user_id,
                # Chat runs have no Run As user; the caller acts.
                run_as=None,
                agent_execution_mode=self._agent_execution_mode,
            )
            subagent = SubagentActivity(
                agent_id=delegated_agent.id, run_id=outcome.child_run_id,
                agent_name=outcome.agent_name, status=outcome.status,
            )
            metadata: dict[str, Any] = {
                "child_run_id": str(outcome.child_run_id),
                "agent": outcome.agent_name,
                "status": outcome.status,
            }
            if not outcome.succeeded:
                if outcome.evidence is not None:
                    metadata["evidence"] = outcome.evidence
                if outcome.output is not None:
                    metadata["partial_output"] = outcome.output

            logger.info(
                f"Delegation to '{outcome.agent_name}' completed with "
                f"status={outcome.status}"
            )

            if not outcome.succeeded:
                return ToolResult(
                    tool_call_id=tool_call.id,
                    tool_name=tool_call.name,
                    result=None,
                    error=(
                        outcome.error
                        or f"Delegation ended with status {outcome.status}"
                    ),
                    duration_ms=outcome.duration_ms,
                    metadata=metadata,
                    subagent=subagent,
                )

            return ToolResult(
                tool_call_id=tool_call.id,
                tool_name=tool_call.name,
                result={
                    "response": str(outcome.output),
                    "agent": outcome.agent_name,
                    "status": outcome.status,
                    "child_run_id": str(outcome.child_run_id),
                },
                error=None,
                duration_ms=outcome.duration_ms,
                metadata=metadata,
                subagent=subagent,
            )

        except ToolError as e:
            return ToolResult(
                tool_call_id=tool_call.id,
                tool_name=tool_call.name,
                result=None,
                error=str(e),
                duration_ms=int((time.time() - start_time) * 1000),
            )
        except Exception as e:
            logger.exception(f"Delegation error for {tool_call.name}: {e}", exc_info=True)
            return ToolResult(
                tool_call_id=tool_call.id,
                tool_name=tool_call.name,
                result=None,
                error=str(e),
                duration_ms=int((time.time() - start_time) * 1000),
            )

    async def _execute_system_tool(
        self,
        tool_call: ToolCallRequest,
        caller: Caller,
        agent: Agent | None = None,
    ) -> ToolResult:
        """Execute a system tool and return the result."""
        from src.services.mcp_server.server import get_system_tool_function

        start_time = time.time()

        func = get_system_tool_function(tool_call.name)
        if not func:
            return ToolResult(
                tool_call_id=tool_call.id,
                tool_name=tool_call.name,
                result=None,
                error=f"System tool '{tool_call.name}' not found",
                duration_ms=int((time.time() - start_time) * 1000),
            )

        try:
            async with self._db() as session:
                refreshed = await refresh_caller(session, caller)
            from src.services.mcp_server.server import context_from_principal

            context = context_from_principal(refreshed.principal)
            context.session = None
            if tool_call.name == "create_knowledge" and agent is not None:
                context.knowledge_write_destinations = list(agent.knowledge_write_destinations or [])
                context.allow_knowledge_namespace_creation = agent.allow_knowledge_namespace_creation

            # Call the tool function
            result = await func(context, **tool_call.arguments)

            duration_ms = int((time.time() - start_time) * 1000)

            # Extract result from ToolResult (FastMCP format)
            # FastMCP ToolResult has 'content' (list[ContentBlock]) and 'structured_content' (dict)
            # ContentBlock items are Pydantic models (TextContent, etc.) - must serialize them
            import pydantic_core

            if hasattr(result, "content") and hasattr(result, "structured_content"):
                result_data = {
                    "content": pydantic_core.to_jsonable_python(result.content),
                    "structured_content": result.structured_content,
                }
            elif hasattr(result, "content"):
                result_data = pydantic_core.to_jsonable_python(result.content)
            else:
                result_data = str(result)

            return ToolResult(
                tool_call_id=tool_call.id,
                tool_name=tool_call.name,
                result=result_data,
                error=None,
                duration_ms=duration_ms,
            )
        except Exception as e:
            logger.exception(f"System tool execution failed: {tool_call.name}")
            return ToolResult(
                tool_call_id=tool_call.id,
                tool_name=tool_call.name,
                result=None,
                error=str(e),
                duration_ms=int((time.time() - start_time) * 1000),
            )

    async def _record_ai_usage(
        self,
        provider: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
        reasoning_tokens: int = 0,
        provider_cost: Decimal | None = None,
        duration_ms: int | None = None,
        conversation_id: UUID | None = None,
        message_id: UUID | None = None,
        organization_id: UUID | None = None,
        user_id: UUID | None = None,
    ) -> None:
        """
        Record AI usage for tracking and cost calculation.

        Args:
            provider: LLM provider name (e.g., 'openai', 'anthropic')
            model: Model identifier
            input_tokens: Number of input tokens used
            output_tokens: Number of output tokens generated
            duration_ms: Request duration in milliseconds
            conversation_id: UUID of the conversation
            message_id: UUID of the generated message
            organization_id: UUID of the organization
            user_id: UUID of the user
        """
        from src.core.cache import get_shared_redis
        from src.services.ai_usage_service import record_ai_usage

        redis_client = await get_shared_redis()
        async with self._db() as session:
            await record_ai_usage(
                session=session,
                redis_client=redis_client,
                provider=provider,
                model=model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cache_read_tokens=cache_read_tokens,
                cache_write_tokens=cache_write_tokens,
                reasoning_tokens=reasoning_tokens,
                provider_cost=provider_cost,
                duration_ms=duration_ms,
                conversation_id=conversation_id,
                message_id=message_id,
                organization_id=organization_id,
                user_id=user_id,
            )
