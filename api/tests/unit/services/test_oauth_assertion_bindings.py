"""Lifecycle locking for configured workload assertion sources."""

from unittest.mock import AsyncMock, Mock, patch

import pytest

from shared.oauth_assertion_sources import AssertionSourceError
from src.services import oauth_assertion_bindings as bindings


@pytest.mark.asyncio
async def test_identity_rows_refreshes_and_locks_the_selected_identity():
    db = Mock()
    result = Mock()
    result.all.return_value = []
    db.scalars = AsyncMock(return_value=result)

    await bindings.identity_rows(db, "source-1", for_update=True)

    query = db.scalars.await_args.args[0]
    assert query._for_update_arg is not None
    assert query.get_execution_options()["populate_existing"] is True


@pytest.mark.asyncio
async def test_exchange_can_lock_the_identity_after_a_connection_lock():
    db = Mock()
    with patch.object(bindings, "identity_rows", new=AsyncMock(return_value=[])) as rows:
        with pytest.raises(AssertionSourceError, match="Identity source is unavailable"):
            await bindings.exchange_bound_source(
                db, "source-1", None, "integration", lock_identity=True,
            )

    rows.assert_awaited_once_with(db, "source-1", for_update=True)
