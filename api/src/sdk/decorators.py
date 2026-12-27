"""
Workflow, Tool, and Data Provider Decorators

Decorators for attaching metadata to executable user code.
No registration - metadata is stored on the function and discovered dynamically.

All executable types are stored in the workflows table with a type discriminator:
- @workflow: type='workflow' - Standard workflows
- @tool: type='tool' - AI agent tools
- @data_provider: type='data_provider' - Data providers for forms/app builder
- @service: type='service' - Long-lived supervised services (connections/listeners)

Parameter information is derived from function signatures - no @param decorator needed.

## Decorator Parameters

Only identity parameters are accepted in decorators. All other configuration
(schedules, timeouts, endpoints, etc.) is managed via the UI/API.

Allowed parameters:
- name: Override function name (stable identifier)
- description: Override docstring
- category: Hint for organization (overridable in UI)
- tags: Hints for filtering (overridable in UI)
- is_tool: Mark as AI agent tool (@workflow only)

Unknown parameters are ignored with a warning for backwards compatibility.
"""

import logging
from collections.abc import Callable
from typing import Any

from src.services.execution.module_loader import (
    DataProviderMetadata,
    ExecutableType,
    WorkflowMetadata,
    WorkflowParameter,
)
from src.services.execution.type_inference import extract_parameters_from_signature

logger = logging.getLogger(__name__)


def _warn_unknown_parameters(decorator_name: str, unknown: dict[str, Any]) -> None:
    """Warn that parameters from older workflow source are ignored."""
    if unknown:
        logger.warning(
            "Unknown @%s parameters ignored: %s. "
            "Configuration should be set via UI/API.",
            decorator_name,
            ", ".join(sorted(unknown)),
        )


def _attach_metadata(
    func: Callable,
    metadata_class: type[WorkflowMetadata] | type[DataProviderMetadata],
    executable_type: ExecutableType,
    *,
    name: str | None,
    description: str | None,
    category: str,
    tags: list[str] | None,
) -> Callable:
    """
    Store identity and signature parameters on the function and return it.

    All executable types use the same attribute name for unified loading.
    Execution and lifecycle config (timeout, schedule, cache TTL) comes from the DB.
    """
    if description is None and func.__doc__:
        # Use first line of docstring
        description = func.__doc__.strip().split('\n')[0].strip()

    metadata = metadata_class(
        name=name or func.__name__,
        description=description or "",
        category=category,
        tags=tags if tags is not None else [],
        type=executable_type,
        source_file_path=func.__code__.co_filename if hasattr(func, '__code__') else None,
        parameters=[
            WorkflowParameter(**param)
            for param in extract_parameters_from_signature(func)
        ],
        function=func,
    )
    func._executable_metadata = metadata  # type: ignore[attr-defined]

    logger.debug(
        f"Decorator applied: {metadata.name} "
        f"({len(metadata.parameters)} params, type={executable_type})"
    )
    return func


def workflow(
    _func: Callable | None = None,
    *,
    # Identity parameters only
    name: str | None = None,
    description: str | None = None,
    category: str = "General",
    tags: list[str] | None = None,
    is_tool: bool = False,
    # Accept unknown params for backwards compatibility
    **kwargs: Any,
):
    """
    Decorator for registering workflow functions.

    Parameters are automatically derived from function signatures.
    Only identity parameters are accepted - all other configuration
    (schedules, timeouts, endpoints) is managed via the UI/API.

    Usage:
        @workflow
        async def greet_user(name: str, count: int = 1) -> dict:
            '''Greet a user multiple times.'''
            return {"greetings": [f"Hello {name}!" for _ in range(count)]}

        @workflow(category="Admin", tags=["user", "m365"])
        async def onboard_user(email: str, license_type: str = "E3") -> dict:
            '''Onboard a new M365 user.'''
            ...

    Args:
        name: Workflow name (defaults to function name)
        description: Description (defaults to first line of docstring)
        category: Category for organization (default: "General")
        tags: Optional list of tags for filtering
        is_tool: If True, register as an AI agent tool. Prefer @tool for new tools.

    Returns:
        Decorated function with _executable_metadata attribute
    """
    _warn_unknown_parameters("workflow", kwargs)

    def decorator(func: Callable) -> Callable:
        return _attach_metadata(
            func,
            WorkflowMetadata,
            "tool" if is_tool else "workflow",
            name=name,
            description=description,
            category=category,
            tags=tags,
        )

    # Support both @workflow and @workflow(...) syntax
    if _func is not None:
        # Called as @workflow without parentheses
        return decorator(_func)
    else:
        # Called as @workflow(...) with arguments
        return decorator


def tool(
    _func: Callable | None = None,
    *,
    # Identity parameters only
    name: str | None = None,
    description: str | None = None,
    category: str = "General",
    tags: list[str] | None = None,
    # Accept unknown params for backwards compatibility
    **kwargs: Any,
):
    """
    Decorator for registering AI agent tools.

    This is an alias for @workflow(is_tool=True) that provides a cleaner API
    for creating workflows specifically designed as AI agent tools.

    Parameters are automatically derived from function signatures.

    Usage:
        @tool
        async def get_user_info(email: str) -> dict:
            '''Get user information by email address.'''
            ...

        @tool(description="Search for users by name or email")
        async def search_users(query: str, limit: int = 10) -> list[dict]:
            '''Search for users matching the query.'''
            ...

    Args:
        name: Tool name (defaults to function name)
        description: LLM-friendly description (defaults to first line of docstring)
        category: Category for organization (default: "General")
        tags: Optional list of tags for filtering

    Returns:
        Decorated function
    """
    # Forward any unknown kwargs to workflow for consistent warning
    return workflow(
        _func,
        name=name,
        description=description,
        category=category,
        tags=tags,
        is_tool=True,
        **kwargs,
    )


def data_provider(
    _func: Callable | None = None,
    *,
    # Identity parameters only
    name: str | None = None,
    description: str | None = None,
    category: str = "General",
    tags: list[str] | None = None,
    # Accept unknown params for backwards compatibility
    **kwargs: Any,
):
    """
    Decorator for registering data provider functions.

    Data providers return dynamic options for form fields and app builder.
    Parameters are automatically derived from function signatures.
    Only identity parameters are accepted - execution configuration is managed via UI/API.

    Data providers are stored in the workflows table with type='data_provider'.

    Usage:
        @data_provider
        async def get_available_licenses() -> list[dict]:
            '''Returns available M365 licenses.'''
            ...

        @data_provider(category="m365")
        async def get_m365_users() -> list[dict]:
            '''Returns M365 users for the organization.'''
            ...

    Args:
        name: Data provider name (defaults to function name)
        description: Human-readable description (defaults to first line of docstring)
        category: Category for organization (default: "General")
        tags: Optional list of tags for filtering

    Returns:
        Decorated function with _executable_metadata attribute
    """
    _warn_unknown_parameters("data_provider", kwargs)

    def decorator(func: Callable) -> Callable:
        return _attach_metadata(
            func,
            DataProviderMetadata,
            "data_provider",
            name=name,
            description=description,
            category=category,
            tags=tags,
        )

    # Support both @data_provider and @data_provider(...) syntax
    if _func is not None:
        # Called as @data_provider without parentheses
        return decorator(_func)
    else:
        # Called as @data_provider(...) with arguments
        return decorator


def service(
    _func: Callable | None = None,
    *,
    # Identity parameters only
    name: str | None = None,
    description: str | None = None,
    category: str = "General",
    tags: list[str] | None = None,
    # Accept unknown params for backwards compatibility
    **kwargs: Any,
):
    """
    Decorator for long-lived supervised service functions.

    Services hold a connection, subscription, or listener indefinitely
    (e.g. Telegram long-polling, Discord gateway, MQTT subscriber) and bridge
    external systems into Bifrost by emitting events. They run under service
    supervision (desired state, fenced leases, restart policy) instead of
    producing a terminal result like workflows.

    Services are stored in the workflows table with type='service'.

    Only identity parameters are accepted - lifecycle configuration
    (startup/restart policy, shutdown grace) is managed via UI/API.

    Usage:
        @service
        async def telegram_bridge() -> None:
            '''Bridge Telegram messages into Bifrost events.'''
            ...

    Args:
        name: Service name (defaults to function name)
        description: Human-readable description (defaults to first line of docstring)
        category: Category for organization (default: "General")
        tags: Optional list of tags for filtering

    Returns:
        Decorated function with _executable_metadata attribute
    """
    _bind_service_runtime()
    _warn_unknown_parameters("service", kwargs)

    def decorator(func: Callable) -> Callable:
        return _attach_metadata(
            func,
            WorkflowMetadata,
            "service",
            name=name,
            description=description,
            category=category,
            tags=tags,
        )

    # Support both @service and @service(...) syntax
    if _func is not None:
        # Called as @service without parentheses
        return decorator(_func)
    else:
        # Called as @service(...) with arguments
        return decorator


# Service supervision SDK: ready() / is_stopping() /
# wait_until_stopping() live on the `service` decorator namespace so user
# code calls `service.ready()` etc. (state in bifrost/_service_runtime.py).
def _bind_service_runtime() -> None:
    """Bind supervision callables to `service` (idempotent rebind).

    Imported lazily: importing bifrost.* at module top would cycle back
    through bifrost/__init__ (which imports this module for
    `from bifrost import service`), silently downgrading
    `bifrost.workflow` to the non-extracting fallback. Re-attaching the
    same callables on repeat calls is harmless, so no once-flag is kept.
    """
    from bifrost._service_runtime import (
        attach_service_runtime as _attach_service_runtime,
    )

    _attach_service_runtime(service)
