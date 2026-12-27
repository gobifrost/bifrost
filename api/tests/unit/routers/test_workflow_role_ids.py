"""Registering and updating a workflow reject bad role IDs alike."""

from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from src.routers.workflows import _parse_existing_role_ids


def _db(existing=()):
    result = Mock()
    result.scalars.return_value.all.return_value = list(existing)
    return Mock(execute=AsyncMock(return_value=result))


async def test_malformed_role_id_is_rejected_before_any_lookup():
    db = _db()
    with pytest.raises(HTTPException) as raised:
        await _parse_existing_role_ids(db, [str(uuid4()), "admins"])
    assert raised.value.status_code == 400
    assert raised.value.detail == "Invalid role ID: 'admins' (expected a UUID)"
    db.execute.assert_not_awaited()


async def test_unknown_role_ids_are_all_named():
    known, first, second = uuid4(), uuid4(), uuid4()
    with pytest.raises(HTTPException) as raised:
        await _parse_existing_role_ids(_db([known]), [str(known), str(first), str(second)])
    assert raised.value.status_code == 404
    assert raised.value.detail == f"Role(s) not found: {first}, {second}"


async def test_existing_role_ids_are_returned_in_order_and_empty_needs_no_lookup():
    roles, db = [uuid4(), uuid4()], _db()
    assert await _parse_existing_role_ids(_db(roles), [str(r) for r in roles]) == roles
    assert await _parse_existing_role_ids(db, []) == []
    db.execute.assert_not_awaited()
