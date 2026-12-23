"""Explicit benchmark. Run with ./test.sh tests/e2e/platform/benchmark_solution_sdk.py -s."""

import pytest

from tests.e2e.platform.test_solution_sdk import exercise_sdk


@pytest.mark.e2e
async def test_ten_thousand_assets(e2e_client, platform_admin, db_session):
    await exercise_sdk(e2e_client, platform_admin, db_session, batches=100)
