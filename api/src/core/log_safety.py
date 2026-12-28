"""Log sanitization for user-controlled values.

Strips control chars and ANSI escape sequences from values that flow into
log statements, preventing log forgery (newline injection, terminal escape
injection) when the application's logger uses plain-text formatters.
"""

import logging
import re
import sys
import traceback
from collections.abc import Iterator
from enum import StrEnum
from typing import Any
from uuid import UUID

_CTRL_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# Reviewed identifiers used by platform log call sites. Fields such as device
# codes, external account identifiers, and arbitrary error details stay private.
_LOG_ID_KEYS = (
    "agent_id",
    "agent_run_id",
    "application_id",
    "attempt_id",
    "delivery_id",
    "dispatch_id",
    "entity_id",
    "event_id",
    "event_source_id",
    "execution_id",
    "form_id",
    "incarnation_id",
    "job_id",
    "notification_id",
    "org_id",
    "organization_id",
    "owner_id",
    "platform_job_id",
    "profile_id",
    "run_id",
    "schedule_id",
    "service_id",
    "solution_export_job_id",
    "solution_id",
    "task_id",
    "user_id",
    "worker_id",
    "workflow_id",
)


class HandledErrorEvent(StrEnum):
    """Log messages for handled errors. Member names supply stable metric labels."""

    PLATFORM_JOB_RUNNER_FAILED = "Platform job runner failed"
    PLATFORM_JOB_SHUTDOWN_RELEASE_FAILED = "Failed to release platform job after worker shutdown"


def log_safe(value: Any, max_len: int = 200) -> str:
    """Sanitize a value for safe inclusion in a log message.

    Replaces \\r and \\n with literal escapes, removes other ASCII control
    chars and ANSI escape sequences, and truncates to ``max_len`` characters.
    Use at log callsites whose interpolated value comes from user input
    (HTTP body, URL param, webhook payload, third-party API response).
    """
    s = str(value).replace("\r", "\\r").replace("\n", "\\n")
    s = _CTRL_RE.sub("", s)
    return s if len(s) <= max_len else s[:max_len] + "..."


def iter_log_ids(record: logging.LogRecord) -> Iterator[tuple[str, str | int | UUID]]:
    """Yield the correlation fields eligible for console output."""
    for key in _LOG_ID_KEYS:
        value = record.__dict__.get(key)
        if isinstance(value, (str, int, UUID)) and not isinstance(value, bool):
            yield key, value


class ServiceLogFormatter(logging.Formatter):
    """Include reviewed correlation IDs on the first line of a service log."""

    def formatMessage(self, record: logging.LogRecord) -> str:  # noqa: N802 — logging API
        message = super().formatMessage(record)
        ids = [f"{key}={log_safe(value)}" for key, value in iter_log_ids(record)]
        if not ids:
            return message
        first_line, newline, rest = message.partition("\n")
        return f"{first_line} {' '.join(ids)}{newline}{rest}"


class WebSocketQueryFilter(logging.Filter):
    """Keep WebSocket credentials out of Uvicorn handshake logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name == "uvicorn.access" and isinstance(record.args, tuple) and len(record.args) == 5:
            client, method, target, version, status = record.args
            if isinstance(target, str) and target.startswith("/ws/"):
                target = re.sub(r"\?.*", "?[redacted]", target)
                record.args = (client, method, target, version, status)
            return True
        message = record.getMessage()
        sanitized = re.sub(r'(/ws/[^?\s"\']*)\?[^\s"\']+', r'\1?[redacted]', message)
        if sanitized != message:
            record.msg = sanitized
            record.args = ()
        return True


def configure_service_logging(
    fmt: str = "%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    *,
    level: int = logging.WARNING,
    force: bool = False,
) -> None:
    """Install the shared service formatter on the console handler."""
    handler = logging.StreamHandler()
    handler.setFormatter(ServiceLogFormatter(fmt))
    logging.basicConfig(handlers=[handler], level=level, force=force)
    for name in ("uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        if not any(isinstance(item, WebSocketQueryFilter) for item in logger.filters):
            logger.addFilter(WebSocketQueryFilter())


def report_handled_error(
    logger: logging.Logger, event: HandledErrorEvent, exc: BaseException, **ids: object
) -> None:
    """Report a caught error on the caller's logger without interrupting recovery."""
    from src.core.telemetry import record_handled_error

    # Keep the logging and telemetry attempts independent. A broken handler
    # or an exception with an invalid __str__ must not prevent recovery.
    try:
        if logger.isEnabledFor(logging.ERROR):
            extra = {key: ids[key] for key in _LOG_ID_KEYS if key in ids}
            logger.error(
                "%s\n%s", event.value, _format_safe_traceback(exc), extra=extra, stacklevel=2,
            )
    except Exception:  # noqa: BLE001, S110 — diagnostics are best effort
        pass

    record_handled_error(event)


def log_safe_exception(
    logger: logging.Logger,
    message: str,
    *args: Any,
) -> None:
    """Log the current exception with safe detail and useful frame locations.

    Frame source lines are intentionally omitted: they can contain credentials.
    Exception messages, notes and chains are escaped and bounded independently
    from the trusted traceback structure.
    """
    if not logger.isEnabledFor(logging.ERROR):
        return
    error = sys.exception()
    logger.error(
        "%s\n%s",
        message % args if args else message,
        _format_safe_traceback(error) if error is not None else "",
    )


def _format_safe_traceback(error: BaseException) -> str:
    lines: list[str] = []
    seen: set[int] = set()

    def append_exception(exc: BaseException) -> None:
        if id(exc) in seen:
            return
        seen.add(id(exc))
        cause = exc.__cause__
        context = exc.__context__
        if cause is not None:
            append_exception(cause)
            lines.append("The above exception was the direct cause of the following exception:")
        elif context is not None and not exc.__suppress_context__:
            append_exception(context)
            lines.append("During handling of the above exception, another exception occurred:")
        lines.append("Traceback (most recent call last):")
        for frame in traceback.extract_tb(exc.__traceback__):
            lines.append(
                f'  File "{log_safe(frame.filename)}", line {frame.lineno}, in {log_safe(frame.name)}'
            )
        lines.append(f"{log_safe(type(exc).__name__)}: {log_safe(exc)}")
        for note in getattr(exc, "__notes__", ()):
            lines.append(log_safe(note))
        if isinstance(exc, BaseExceptionGroup):
            for child in exc.exceptions:
                append_exception(child)

    append_exception(error)
    return "\n".join(lines)
