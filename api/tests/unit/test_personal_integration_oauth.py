"""Personal integration OAuth contracts."""

from uuid import uuid4

import pytest

from shared.sdk_integrations import IntegrationServiceError, personal_reauth_error


def test_personal_reauth_error_has_stable_action_metadata() -> None:
    """A missing personal credential is actionable without exposing a token."""
    integration_id = uuid4()

    error = personal_reauth_error(
        integration_id=integration_id,
        connection_name="Calendar",
        requirement_ref=f"integration:{integration_id}:default",
        reason="connect",
    )

    assert error.status_code == 424
    assert error.error_type == "needs_reauth"
    assert error.metadata == {
        "reauth_url": f"/me/connections/integration/{integration_id}/connect",
        "connection_id": str(integration_id),
        "kind": "integration",
        "connection_name": "Calendar",
        "reason": "connect",
        "requirement_ref": f"integration:{integration_id}:default",
    }
    assert "Calendar" in error.detail


@pytest.mark.asyncio
async def test_personal_lookup_rejects_runtime_callers_before_service_token_lookup() -> None:
    """An unattended run may not obtain a person's OAuth credential."""
    from unittest.mock import MagicMock

    from shared.sdk_integrations import require_personal_connection_caller

    caller = MagicMock()
    caller.principal.runtime_authority = object()
    caller.principal.engine_execution_id = "execution-id"

    with pytest.raises(IntegrationServiceError) as error:
        await require_personal_connection_caller(caller)

    assert error.value.status_code == 424
    assert error.value.error_type == "needs_reauth"


@pytest.mark.asyncio
async def test_personal_lookup_allows_a_direct_human_workflow_runtime(monkeypatch) -> None:
    """A signed-in person may use their own grant from their workflow child."""
    from types import SimpleNamespace

    from shared.sdk_integrations import require_personal_connection_caller
    import src.services.authorization.runtime as runtime_authorization

    user_id = uuid4()
    runtime = SimpleNamespace(
        kind="workflow_execution",
        acting_user_id=user_id,
        started_by_user_id=user_id,
        run_user=SimpleNamespace(user_id=user_id, is_active=True),
    )
    caller = SimpleNamespace(
        principal=SimpleNamespace(
            user_id=user_id,
            embed=False,
            runtime_authority=runtime,
            engine_execution_id=str(uuid4()),
            service_id=None,
            service_attempt_id=None,
            workload_credential_id=None,
        )
    )

    async def human_provenance(_session, _runtime):
        return SimpleNamespace(origin="human")

    monkeypatch.setattr(runtime_authorization, "load_execution_provenance", human_provenance)

    await require_personal_connection_caller(caller, object())


@pytest.mark.asyncio
async def test_personal_lookup_rechecks_a_scheduled_users_current_access(monkeypatch) -> None:
    """A delayed human run cannot use a personal grant after deactivation."""
    from types import SimpleNamespace

    from shared.sdk_integrations import require_personal_connection_caller
    import src.services.authorization.runtime as runtime_authorization

    user_id = uuid4()
    runtime = SimpleNamespace(
        kind="workflow_execution",
        acting_user_id=user_id,
        started_by_user_id=user_id,
        run_user=SimpleNamespace(user_id=user_id, is_active=False),
    )
    caller = SimpleNamespace(
        principal=SimpleNamespace(
            user_id=user_id,
            embed=False,
            runtime_authority=runtime,
            engine_execution_id=str(uuid4()),
            service_id=None,
            service_attempt_id=None,
            workload_credential_id=None,
        )
    )

    async def human_provenance(_session, _runtime):
        return SimpleNamespace(origin="human")

    monkeypatch.setattr(runtime_authorization, "load_execution_provenance", human_provenance)

    with pytest.raises(IntegrationServiceError) as error:
        await require_personal_connection_caller(caller, object())

    assert error.value.status_code == 424
    assert error.value.error_type == "needs_reauth"


@pytest.mark.asyncio
async def test_personal_lookup_uses_only_the_exact_user_credential(monkeypatch) -> None:
    """The personal path must not ask an org-token resolver for a fallback."""
    from types import SimpleNamespace

    from shared.sdk_integrations import get_personal_sdk_integration_dict
    import src.repositories.oauth as oauth_repositories

    calls: list[tuple[object, object, object]] = []

    class ExactPersonalTokens:
        def __init__(self, _session, org_id, **_kwargs) -> None:
            self.org_id = org_id

        async def get_exact_personal_for_provider(self, provider_id, user_id):
            calls.append((self.org_id, provider_id, user_id))
            return None

    monkeypatch.setattr(oauth_repositories, "OAuthTokenRepository", ExactPersonalTokens)
    integration_id = uuid4()
    provider_id = uuid4()
    user_id = uuid4()
    definition = SimpleNamespace(
        id=integration_id,
        name="Calendar",
        allow_personal_connections=True,
        config_schema=[],
        connection_fields=[],
        entity_id=None,
    )
    integration = SimpleNamespace(
        id=integration_id,
        instance_key="default",
        oauth_provider=SimpleNamespace(id=provider_id),
    )
    caller = SimpleNamespace(
        principal=SimpleNamespace(
            user_id=user_id,
            embed=False,
            runtime_authority=None,
            engine_execution_id=None,
            service_id=None,
            service_attempt_id=None,
            workload_credential_id=None,
        )
    )

    organization_id = uuid4()
    with pytest.raises(IntegrationServiceError) as error:
        await get_personal_sdk_integration_dict(
            object(),
            definition=definition,
            integration=integration,
            mapping=None,
            org_id=organization_id,
            caller=caller,
            repo=object(),
            can_read_secrets=False,
        )

    assert calls == [
        (organization_id, provider_id, user_id),
        (None, provider_id, user_id),
    ]
    assert error.value.error_type == "needs_reauth"
    assert error.value.metadata["reason"] == "connect"


@pytest.mark.asyncio
async def test_unscoped_personal_template_prefers_a_user_only_credential(monkeypatch) -> None:
    """A template without org configuration must not create an org-bound grant."""
    from types import SimpleNamespace

    from shared.sdk_integrations import resolve_personal_credential_scope
    import src.repositories.oauth as oauth_repositories

    organization_id = uuid4()
    user_id = uuid4()
    provider_id = uuid4()
    lookups: list[tuple[object, object, object]] = []

    class ExactPersonalTokens:
        def __init__(self, _session, org_id, **_kwargs) -> None:
            self.org_id = org_id

        async def get_exact_personal_for_provider(self, requested_provider_id, requested_user_id):
            lookups.append((self.org_id, requested_provider_id, requested_user_id))
            return None

    monkeypatch.setattr(oauth_repositories, "OAuthTokenRepository", ExactPersonalTokens)

    scope = await resolve_personal_credential_scope(
        object(),
        definition=SimpleNamespace(connection_fields=[]),
        integration=SimpleNamespace(
            oauth_provider=SimpleNamespace(
                authorization_url="https://example.test/authorize",
                token_url="https://example.test/token",
                audience=None,
                scopes=[],
            )
        ),
        mapping=SimpleNamespace(entity_id="shared-tenant", connection_field_overrides={}),
        organization_id=organization_id,
        provider_id=provider_id,
        user_id=user_id,
    )

    assert scope is None
    assert lookups == [(organization_id, provider_id, user_id)]


@pytest.mark.asyncio
async def test_personal_credential_scope_keeps_an_existing_org_bound_grant(monkeypatch) -> None:
    """Existing org-bound grants remain usable while new templates stay user-only."""
    from types import SimpleNamespace

    from shared.sdk_integrations import resolve_personal_credential_scope
    import src.repositories.oauth as oauth_repositories

    organization_id = uuid4()

    class ExactPersonalTokens:
        def __init__(self, _session, org_id, **_kwargs) -> None:
            self.org_id = org_id

        async def get_exact_personal_for_provider(self, *_args):
            return SimpleNamespace() if self.org_id == organization_id else None

    monkeypatch.setattr(oauth_repositories, "OAuthTokenRepository", ExactPersonalTokens)

    scope = await resolve_personal_credential_scope(
        object(),
        definition=SimpleNamespace(
            connection_fields=[],
        ),
        integration=SimpleNamespace(
            oauth_provider=SimpleNamespace(
                authorization_url="https://example.test/authorize",
                token_url="https://example.test/token",
                audience=None,
                scopes=[],
            )
        ),
        mapping=None,
        organization_id=organization_id,
        provider_id=uuid4(),
        user_id=uuid4(),
    )

    assert scope == organization_id


@pytest.mark.asyncio
async def test_unrelated_mapping_does_not_change_an_unscoped_destination() -> None:
    """Shared mapping metadata cannot redirect a user-only OAuth grant."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from shared.sdk_integrations import resolve_personal_oauth_destination

    provider = SimpleNamespace(
        oauth_flow_type="authorization_code",
        authorization_url="https://example.test/authorize",
        token_url="https://example.test/token",
        token_url_defaults={},
        scopes=["profile.read"],
        audience=None,
        client_id="public-client",
    )
    definition = SimpleNamespace(name="Calendar", connection_fields=[], entity_id=None)
    integration = SimpleNamespace(
        oauth_provider=provider,
        default_entity_id=None,
        entity_id=None,
    )
    mapping = SimpleNamespace(entity_id="shared-tenant", connection_field_overrides={})

    direct, direct_fingerprint = await resolve_personal_oauth_destination(
        AsyncMock(),
        definition=definition,
        integration=integration,
        mapping=None,
        organization_id=None,
        personal_values={},
    )
    mapped, mapped_fingerprint = await resolve_personal_oauth_destination(
        AsyncMock(),
        definition=definition,
        integration=integration,
        mapping=mapping,
        organization_id=None,
        personal_values={},
    )

    assert mapped == direct
    assert mapped_fingerprint == direct_fingerprint


@pytest.mark.asyncio
@pytest.mark.parametrize("other_owner", [False, True])
async def test_agent_tool_requires_its_own_interactive_user(monkeypatch, other_owner):
    """An unattended tool and a tool for a different user cannot borrow this grant."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from shared.execution_provenance import ExecutionProvenance
    from shared.sdk_integrations import require_personal_connection_caller
    from src.services.authorization import runtime as runtime_authorization

    user_id = uuid4()
    runtime = SimpleNamespace(
        kind="workflow_execution", credential_id=uuid4(), acting_user_id=user_id,
        started_by_user_id=user_id, run_user=SimpleNamespace(user_id=user_id, is_active=True),
    )
    caller = SimpleNamespace(principal=SimpleNamespace(
        user_id=user_id, embed=False, runtime_authority=runtime,
        service_id=None, service_attempt_id=None, workload_credential_id=None,
    ))
    monkeypatch.setattr(
        runtime_authorization, "load_execution_provenance",
        AsyncMock(return_value=ExecutionProvenance("agent", uuid4())),
    )
    session = AsyncMock()
    session.scalar.return_value = str(uuid4()) if other_owner else None
    with pytest.raises(IntegrationServiceError):
        await require_personal_connection_caller(caller, session)
