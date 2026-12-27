"""Steer the kernel's out-of-memory killer toward work, away from executors.

Standard library only: forked workflow children import it, and they must not
load database libraries.
"""

from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

# The kernel's out-of-memory preference for work processes (the maximum).
OOM_SCORE_ADJ_WORK = 1000


def volunteer_for_oom_kill() -> None:
    """Make this process the kernel's first choice when memory runs out.

    Called by every forked run and platform-job runner as it starts, so an
    out-of-memory kill takes a piece of work, never the executor that would
    record its failure. Raising one's own score needs no privilege.

    A non-dumpable process cannot open its own ``oom_score_adj`` for writing;
    one that volunteered earlier (``shared.process_credentials``) or
    inherited the score (``ForkOomScore``) is left as it is.
    """
    try:
        with open("/proc/self/oom_score_adj") as score:
            if int(score.read()) == OOM_SCORE_ADJ_WORK:
                return
        with open("/proc/self/oom_score_adj", "w") as score:
            score.write(str(OOM_SCORE_ADJ_WORK))
    except OSError:
        # No /proc (macOS development): there is no OOM killer to steer.
        logger.debug("Could not set oom_score_adj", exc_info=True)


class ForkOomScore:
    """Fork children at the work score from a non-dumpable parent.

    Such a parent's children are non-dumpable from birth, so they cannot
    write their own ``oom_score_adj``. The score is inherited at ``fork``:
    the parent opens its own file while still dumpable, raises it around each
    fork and restores it. Restoring to the inherited value needs no
    privilege. Construct before ``make_non_dumpable``.
    """

    def __init__(self) -> None:
        self._fd = os.open("/proc/self/oom_score_adj", os.O_RDWR | os.O_CLOEXEC)
        self._own = os.pread(self._fd, 16, 0).strip()

    def fork(self) -> int:
        """``os.fork()`` with the child at ``OOM_SCORE_ADJ_WORK``."""
        os.pwrite(self._fd, str(OOM_SCORE_ADJ_WORK).encode(), 0)
        try:
            pid = os.fork()
        except BaseException:
            os.pwrite(self._fd, self._own, 0)
            raise
        if pid == 0:
            os.close(self._fd)
        else:
            os.pwrite(self._fd, self._own, 0)
        return pid


__all__ = ["OOM_SCORE_ADJ_WORK", "ForkOomScore", "volunteer_for_oom_kill"]
