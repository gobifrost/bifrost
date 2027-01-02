"""Support sessions cannot create durable target authentication credentials."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException, Request

from src.core.principal import UserPrincipal


@pytest.fixture
def support_user() -> UserPrincipal:
    return UserPrincipal(
        user_id=uuid4(),
        email="target@example.test",
        organization_id=uuid4(),
        impersonated_by_user_id=uuid4(),
        impersonation_session_id=uuid4(),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("module_name", ["mfa", "passkeys"])
async def test_account_browser_dependency_rejects_support_session(support_user, module_name):
    from fastapi import Request
    from src.routers import mfa, passkeys

    module = {"mfa": mfa, "passkeys": passkeys}[module_name]
    with pytest.raises(HTTPException) as error:
        await module._require_account_browser(Request({"type": "http", "headers": []}), support_user)
    assert error.value.status_code == 403
    assert "Exit impersonation" in error.value.detail


@pytest.mark.asyncio
async def test_password_change_rejects_a_support_session_before_database_or_hash_effects(
    support_user: UserPrincipal,
) -> None:
    from src.models import PasswordChange
    from src.routers import profile

    db = AsyncMock()
    query_result = MagicMock()
    query_result.scalar_one_or_none.return_value = SimpleNamespace(hashed_password=None)
    db.execute.return_value = query_result

    with patch("src.routers.profile.get_password_hash") as get_password_hash:
        with pytest.raises(HTTPException) as error:
            await profile.change_password(
                PasswordChange(new_password="New-password-42!"), Request({"type": "http", "headers": []}), support_user, db
            )

    assert (error.value.status_code, error.value.detail) == (
        403,
        "Exit impersonation before connecting an app",
    )
    db.execute.assert_not_awaited()
    get_password_hash.assert_not_called()
