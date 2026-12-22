"""Best-effort milestones for the main thread of a one-shot workflow child."""

import os
import threading
from contextlib import contextmanager
from enum import IntEnum
from typing import Iterator

# One byte per transition. Mark saturation explicitly so a stale refresh
# marker cannot be mistaken for the current stage at the deadline.
MAX_MARKERS = 64


class Stage(IntEnum):
    WORK_RECEIVED = 1
    PREPARING_MODULES = 2
    READING_SOURCE = 3
    LOADING_MODULE = 4
    SDK_CONTEXT_READY = 5
    RUNNING_WORKFLOW = 6
    SYNC_TOKEN_REFRESH = 7
    RETURNING_RESULT = 8


# Only the child thread that received the work owns this channel. A background
# SDK request must not overwrite the workflow thread's stage.
_state = threading.local()


def start_reporting(fd: int) -> None:
    # The sole work item has been consumed. The reverse direction carries
    # raw bytes only, never pickles, and diagnostics must never block a run.
    try:
        os.set_blocking(fd, False)
    except OSError:
        return
    from bifrost.client import _thread_local

    _state.remaining = MAX_MARKERS
    _state.fd = fd
    report(Stage.WORK_RECEIVED)
    _thread_local.sync_refresh_scope = sync_refresh_stage


def report(stage: Stage) -> None:
    fd = getattr(_state, "fd", None)
    if fd is None:
        return
    _state.remaining -= 1
    _state.stage = stage
    try:
        os.write(fd, bytes([stage]))
        if not _state.remaining:
            _state.fd = None
    except OSError:
        # The launcher may already have closed its end during cancellation.
        _state.fd = None


@contextmanager
def sync_refresh_stage() -> Iterator[None]:
    previous = _state.stage
    report(Stage.SYNC_TOKEN_REFRESH)
    try:
        yield
    finally:
        report(previous)
