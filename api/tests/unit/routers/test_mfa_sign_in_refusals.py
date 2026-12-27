"""Both password MFA steps refuse the same users, before checking any code."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException, Response
from starlette.requests import Request

from shared.identities import IdentityKind
from src.routers import auth
from src.services.oauth_config_service import PASSWORD_SSO_ONLY_DETAIL


def _user(**overrides) -> SimpleNamespace:
    return SimpleNamespace(
        **{"id": uuid4(), "email": "kim@example.com", "is_active": True, "identity_kind": None} | overrides
    )


def _request(token: str) -> Request:
    async def receive():
        return {"type": "http.request", "body": json.dumps({"code": "123456"}).encode()}

    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/auth/mfa",
            "headers": [(b"authorization", f"Bearer {token}".encode())],
            "client": ("127.0.0.1", 1),
        },
        receive,
    )


async def _enroll(user_id, db):
    token = auth.create_mfa_token(str(user_id), purpose="mfa_setup")
    await auth.mfa_initial_verify(Response(), db, _request(token))


async def _login(user_id, db):
    token = auth.create_mfa_token(str(user_id), purpose="mfa_verify")
    body = auth.MFAVerifyRequest(mfa_token=token, code="123456")
    await auth.verify_mfa_login(Response(), body, _request(token), db)


# Each user also fails every later check, so the expected refusal pins the order.
INACTIVE = _user(is_active=False, identity_kind=IdentityKind.GLOBAL_DEFAULT)
IDENTITY = _user(identity_kind=IdentityKind.GLOBAL_DEFAULT)
PASSWORD_DISABLED = _user()


@pytest.mark.asyncio
@pytest.mark.parametrize("step", [_enroll, _login])
@pytest.mark.parametrize(
    ("user", "status_code", "detail", "audited"),
    [
        (None, 401, "User not found or inactive", False),
        (INACTIVE, 401, "User not found or inactive", False),
        (IDENTITY, 401, "Invalid credentials", False),
        (PASSWORD_DISABLED, 403, PASSWORD_SSO_ONLY_DETAIL, True),
    ],
    ids=["missing", "inactive", "identity", "password-disabled"],
)
async def test_mfa_steps_refuse_ineligible_users(step, user, status_code, detail, audited):
    db = AsyncMock()
    policy = MagicMock(is_password_allowed_for=AsyncMock(return_value=False))
    with (
        patch.object(auth, "UserRepository", return_value=MagicMock(get_by_id=AsyncMock(return_value=user))),
        patch.object(auth, "OAuthConfigService", return_value=policy),
        patch.object(auth, "emit_audit", AsyncMock()) as audit,
        patch.object(auth.mfa_limiter, "check", AsyncMock()),
        patch("src.services.mfa_service.MFAService") as mfa_service,
        pytest.raises(HTTPException) as refusal,
    ):
        await step(user.id if user else uuid4(), db)

    assert (refusal.value.status_code, refusal.value.detail) == (status_code, detail)
    mfa_service.assert_not_called()
    if audited:
        assert audit.await_args.kwargs["details"]["reason"] == "sso_only_password_disabled"
        db.commit.assert_awaited_once()
    else:
        audit.assert_not_awaited()
        db.commit.assert_not_awaited()
