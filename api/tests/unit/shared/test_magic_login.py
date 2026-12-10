"""Credential issuing requires a live actor and a separate workflow approval."""

from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from shared.magic_login import (
    ISSUE_LOGIN_LINKS,
    MagicLoginUnavailable,
    is_magic_login_enabled,
    require_issuer,
    validate_redirect_path,
)
from shared.models import MagicLoginIssueRequest
from src.core.principal import UserPrincipal
from src.models.contracts.workflow_permissions import WorkflowGrant, WorkflowPermissionMode
from src.services.authorization.context import AuthorizationContext
from src.services.authorization.enforce import Caller, PermissionDenied
from src.services.authorization.explain import Powers, RunUser
from src.services.authorization.runtime import RuntimeAuthority


@pytest.mark.parametrize("path", [
    "https://example.com", "//example.com", "/\\example.com", "/%2fexample.com",
    "/a/../b", "/a/./b", "/auth/logout", "/api/anything", "/apps/hello?next=//example.com",
])
def test_redirect_rejects_non_page_paths(path: str) -> None:
    with pytest.raises(ValueError):
        validate_redirect_path(path)


def test_redirect_keeps_the_instance_relative_deep_link() -> None:
    assert validate_redirect_path("/apps/review-desk/surveys/quarterly") == "/apps/review-desk/surveys/quarterly"


@pytest.fixture
def issuer() -> Caller:
    user_id, org_id = uuid4(), uuid4()
    context = AuthorizationContext(user_id, org_id, uuid4(), False, frozenset({ISSUE_LOGIN_LINKS}))
    principal = UserPrincipal(user_id, "issuer@example.com", org_id, auth_session_id=uuid4())
    return Caller(principal, context)


def test_user_permission_stays_at_its_organization(issuer: Caller) -> None:
    org_id = issuer.principal.organization_id
    assert org_id is not None
    require_issuer(issuer, org_id)
    with pytest.raises(PermissionDenied):
        require_issuer(issuer, uuid4())


def test_unattended_workflow_requires_actor_permission_and_named_workflow_grant(issuer: Caller) -> None:
    assert issuer.ctx is not None
    org_id = issuer.ctx.home_organization_id
    assert org_id is not None
    identity_id = issuer.ctx.user_id
    runtime = RuntimeAuthority(
        kind="workflow_execution",
        credential_id=uuid4(),
        run_user=RunUser(identity_id, issuer.ctx, "custom", True),
        powers=Powers(WorkflowPermissionMode.RESTRICTED, (WorkflowGrant(permission=ISSUE_LOGIN_LINKS),)),
        acting_user_id=identity_id,
        organization_id=org_id,
        workflow_id=uuid4(),
        started_by_user_id=identity_id,
        root_execution_id=None,
    )
    principal = replace(issuer.principal, auth_session_id=None, runtime_authority=runtime)
    require_issuer(Caller(principal, issuer.ctx), org_id)

    full_workflow = replace(runtime, powers=Powers(WorkflowPermissionMode.FULL, ()))
    with pytest.raises(MagicLoginUnavailable, match="explicit"):
        require_issuer(Caller(replace(principal, runtime_authority=full_workflow), issuer.ctx), org_id)

    with pytest.raises(PermissionDenied):
        require_issuer(Caller(principal, replace(issuer.ctx, base_permissions=frozenset())), org_id)

    with pytest.raises(MagicLoginUnavailable, match="explicit"):
        require_issuer(Caller(principal, issuer.ctx), uuid4())


@pytest.mark.parametrize(("fields", "expected"), [
    ({}, None),
    ({"display_name": "  \t "}, None),
    ({"display_name": "  Review Desk  "}, "Review Desk"),
    ({"display_name": "<Review Desk>"}, "<Review Desk>"),
])
def test_display_name_is_optional_trimmed_plain_text(fields: dict, expected: str | None) -> None:
    assert MagicLoginIssueRequest.model_validate(fields).display_name == expected


@pytest.mark.parametrize("display_name", ["x" * 81, "Review\nDesk", "Review\u202eDesk"])
def test_display_name_requires_bounded_printable_text(display_name: str) -> None:
    with pytest.raises(ValidationError):
        MagicLoginIssueRequest(display_name=display_name)


@pytest.mark.parametrize(("environment", "url", "enabled", "mfa", "expected"), [
    ("development", "http://localhost:3000", False, False, True),
    ("testing", "http://localhost:3000", False, True, True),
    ("production", "https://bifrost.example.com", False, False, False),
    ("production", "https://bifrost.example.com", True, True, False),
    ("production", "http://bifrost.example.com", True, False, False),
    ("production", "https://bifrost.example.com/subpath", True, False, False),
    ("production", "https://bifrost.example.com", True, False, True),
])
def test_magic_login_respects_release_and_mfa_policy(
    monkeypatch: pytest.MonkeyPatch, environment: str, url: str, enabled: bool, mfa: bool, expected: bool,
) -> None:
    monkeypatch.setattr("shared.magic_login.get_settings", lambda: SimpleNamespace(
        environment=environment, public_url=url, magic_login_enabled=enabled, mfa_enabled=mfa,
    ))
    assert is_magic_login_enabled() is expected
