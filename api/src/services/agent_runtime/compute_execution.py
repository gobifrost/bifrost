"""Select the model-loop runtime for one API-owned execution scope."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any
from uuid import UUID

from src.services.agent_runtime.compute import (
    AgentRuntimePlan,
    BuiltAgentRuntime,
    build_agent_runtime as build_local_agent_runtime,
)

if TYPE_CHECKING:
    from src.services.authorization.agent_runtime import AgentRunCaller

RuntimeBuilder = Callable[..., BuiltAgentRuntime]
_runtime_builder: ContextVar[RuntimeBuilder | None] = ContextVar(
    "api_agent_compute_builder", default=None,
)
_runtime_caller: ContextVar[AgentRunCaller | None] = ContextVar(
    "api_agent_compute_root_caller", default=None,
)


@contextmanager
def agent_compute_execution(
    builder: RuntimeBuilder, *, root_caller: AgentRunCaller | None = None,
) -> Iterator[None]:
    """Bind physical compute to this API run and its authorized delegates."""
    builder_token = _runtime_builder.set(builder)
    caller_token = _runtime_caller.set(root_caller)
    try:
        yield
    finally:
        _runtime_caller.reset(caller_token)
        _runtime_builder.reset(builder_token)


def agent_compute_root_caller(run_id: UUID) -> AgentRunCaller | None:
    caller = _runtime_caller.get()
    if caller is not None and caller.run_id != run_id:
        raise ValueError("Agent compute caller does not match the claimed run")
    return caller


def build_agent_runtime(plan: AgentRuntimePlan, **callbacks: Any) -> BuiltAgentRuntime:
    builder = _runtime_builder.get()
    if builder is None:
        return build_local_agent_runtime(plan, **callbacks)
    return builder(plan, **callbacks)


def is_agent_compute_execution() -> bool:
    """Whether callbacks belong to an API-owned physical compute scope."""
    return _runtime_builder.get() is not None
