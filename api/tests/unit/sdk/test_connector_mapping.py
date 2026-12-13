"""Tenant and sender mappings for authenticated connector events."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from bifrost import UserError, integrations, users

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("status,org", [
    ("unique", "org"), ("unique", None), ("ambiguous", None),
    ("not_found_in_authorized_scope", None),
])
async def test_route_requires_one_non_global_mapping(monkeypatch, status, org):
    mapping = SimpleNamespace(entity_id="42", organization_id=org, instance_key="west")
    lookup = AsyncMock(return_value=SimpleNamespace(status=status, mapping=mapping))
    monkeypatch.setattr(integrations, "find_mapping", lookup)
    if org:
        assert await integrations.require_mapping("PSA", "42", instance="west") is mapping
    else:
        with pytest.raises(UserError):
            await integrations.require_mapping("PSA", "42", instance="west")
    lookup.assert_awaited_once_with("PSA", "42", instance="west")


async def test_verified_aliases_resolve_one_active_user(monkeypatch):
    user = SimpleNamespace(id="1", is_active=True, is_verified=True, identity_kind=None, organization_id="org", email="user@example.org")
    lookup = AsyncMock(side_effect=[None, user])
    monkeypatch.setattr(users, "get", lookup)
    assert await users.require_active(
        ["alias@example.org", " User@example.org ", "user@example.org"], organization_id="org",
    ) is user
    assert lookup.await_count == 2


@pytest.mark.parametrize("second", [
    dict(id="2"), dict(is_active=False), dict(is_verified=False), dict(identity_kind="custom"), dict(organization_id="other"),
    dict(email="unexpected@example.org"),
])
async def test_conflicting_directory_identity_is_rejected(monkeypatch, second):
    user = dict(id="1", is_active=True, is_verified=True, identity_kind=None, organization_id="org", email="a@example.org")
    other = {**user, "email": "b@example.org", **second}
    monkeypatch.setattr(users, "get", AsyncMock(side_effect=[SimpleNamespace(**user), SimpleNamespace(**other)]))
    with pytest.raises(UserError):
        await users.require_active(["a@example.org", "b@example.org"], organization_id="org")


async def test_unmapped_sender_cannot_run(monkeypatch):
    monkeypatch.setattr(users, "get", AsyncMock(return_value=None))
    with pytest.raises(UserError):
        await users.require_active(["unknown@example.org"], organization_id="org")


async def test_explicit_instance_cannot_resolve_to_a_default_mapping(monkeypatch):
    mapping = SimpleNamespace(entity_id="42", organization_id="org", instance_key="default")
    result = SimpleNamespace(status="unique", mapping=mapping)
    monkeypatch.setattr(integrations, "find_mapping", AsyncMock(return_value=result))
    with pytest.raises(RuntimeError, match="requested instance"):
        await integrations.require_mapping("PSA", "42", instance="west")
