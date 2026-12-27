"""Scheduler container entry point for the physical remote launcher.

The API owns platform control and claims. This process retains the scheduler
heartbeat and readiness files expected by existing Kubernetes probes while it
connects to the API as a physical launcher.
"""

import asyncio
import logging
import sys
from pathlib import Path

from src.core.log_safety import configure_service_logging
from src.scheduler.health import clear_ready, heartbeat_loop, mark_ready, write_heartbeat


SERVICE_ACCOUNT_TOKEN_PATH = Path("/var/run/secrets/kubernetes.io/serviceaccount/token")

configure_service_logging(level=logging.INFO)


async def main() -> int:
    from src.worker.remote.launcher import run_launcher

    clear_ready()
    write_heartbeat()
    heartbeat = asyncio.create_task(heartbeat_loop(), name="scheduler-liveness")
    try:
        if not SERVICE_ACCOUNT_TOKEN_PATH.is_file():
            return await run_launcher(on_ready=mark_ready, on_stop=clear_ready)
        from src.scheduler.kubernetes_host import legacy_control_process

        async with legacy_control_process():
            return await run_launcher(on_ready=mark_ready, on_stop=clear_ready)
    finally:
        heartbeat.cancel()
        await asyncio.gather(heartbeat, return_exceptions=True)
        clear_ready()


if __name__ == "__main__":
    from shared.process_credentials import make_non_dumpable

    # This container hosts a physical launcher too: deny its workflow
    # children this process's environment (platform credentials).
    make_non_dumpable()
    sys.exit(asyncio.run(main()))
