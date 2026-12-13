import os
import subprocess
from functools import lru_cache


# First stable release floor for the message-bound SDK.
MIN_CLI_VERSION = "2.1.1"


def minimum_cli_for_build(version: str) -> str:
    """During this release's development series use the API-matched CLI.

    A merge-queue candidate's immutable timestamp isn't known at authoring
    time. Guessing it would admit older builds that still use the retired addressed endpoints.
    """
    if version.startswith(f"{MIN_CLI_VERSION}-dev."):
        return version.partition("+")[0]
    return MIN_CLI_VERSION


@lru_cache(maxsize=1)
def get_version() -> str:
    if v := os.environ.get("BIFROST_VERSION"):
        return v
    try:
        return subprocess.check_output(
            ["git", "describe", "--tags", "--always", "--dirty"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        return "unknown"
