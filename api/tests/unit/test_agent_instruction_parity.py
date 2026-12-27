"""Keep the shared repository instructions for Codex and Claude in sync."""

from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
CODEX_SECTION = b"\n## Codex repo-local skills\n"


def test_shared_agent_instructions_match() -> None:
    agents = (REPO_ROOT / "AGENTS.md").read_bytes()
    claude = (REPO_ROOT / "CLAUDE.md").read_bytes()
    intro, codex_heading, codex_tail = agents.partition(CODEX_SECTION)
    _, next_heading, remaining = codex_tail.partition(b"\n## ")

    assert codex_heading, "AGENTS.md must declare its Codex-specific section"
    assert next_heading, "AGENTS.md must contain shared sections after the Codex-specific section"
    if intro + next_heading + remaining != claude:
        pytest.fail(
            "AGENTS.md must match CLAUDE.md outside the 'Codex repo-local skills' section",
            pytrace=False,
        )
