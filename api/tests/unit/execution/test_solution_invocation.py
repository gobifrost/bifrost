"""Solution call authorization and scoped Python imports."""

from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from src.core import module_cache_sync as imports
from src.services.execution import solution_invocation as sdk


def _install(org=None):
    return SimpleNamespace(
        id=uuid4(),
        organization_id=org,
        status="active",
        allow_sdk_access=True,
        allow_inbound_access=False,
        updated_at=datetime.now(timezone.utc),
        sdk_exports={"records": {"upsert": {"path": "api.py"}}},
        sdk_source_hashes={"api.py": "hash"},
    )


@pytest.fixture
def caller(monkeypatch):
    monkeypatch.setattr(sdk, "load_caller", AsyncMock())
    monkeypatch.setattr(sdk, "allows_permission", lambda *_: True)
    monkeypatch.setattr(
        sdk, "user_reach", lambda _: SimpleNamespace(covers=lambda _: True)
    )
    return SimpleNamespace(
        runtime_authority=SimpleNamespace(
            kind="workflow_execution", organization_id=uuid4(), solution_active=True
        )
    )


async def _resolve(caller, rows, function="upsert"):
    db = MagicMock()
    db.scalars = AsyncMock(return_value=MagicMock(all=lambda: rows))
    return await sdk.resolve_export(
        db, caller, sdk.Invocation(slug="docs", module="records", function=function)
    )


async def test_org_install_wins_even_when_inbound_is_sealed(caller):
    own = _install(caller.runtime_authority.organization_id)
    target, _ = await _resolve(caller, [_install(), own])
    assert target is own


@pytest.mark.parametrize(
    "reason", ["disabled", "inactive", "missing", "ambiguous", "foreign", "private"]
)
async def test_denied_install_never_falls_through_to_workspace_or_global(
    caller, monkeypatch, reason
):
    own = _install(caller.runtime_authority.organization_id)
    rows = [_install(), own]
    if reason == "disabled":
        own.allow_sdk_access = False
    if reason == "inactive":
        own.status = "inactive"
    if reason == "missing":
        rows = []
    if reason == "ambiguous":
        rows.append(_install(own.organization_id))
    if reason == "foreign":
        monkeypatch.setattr(
            sdk, "user_reach", lambda _: SimpleNamespace(covers=lambda _: False)
        )
    with pytest.raises(HTTPException) as denied:
        await _resolve(caller, rows, "private" if reason == "private" else "upsert")
    assert denied.value.status_code == 404


async def test_workflow_permission_required(caller, monkeypatch):
    monkeypatch.setattr(sdk, "allows_permission", lambda *_: False)
    with pytest.raises(HTTPException) as denied:
        await _resolve(caller, [_install()])
    assert denied.value.status_code == 403


@pytest.mark.parametrize("outbound", [True, False])
async def test_export_module_scope_obeys_target_outbound(monkeypatch, outbound):
    from shared.sdk_modules import module_scope_for_principal
    from src.services import solution_scope
    from src.services.authorization import enforce

    target = _install()
    target.allow_outbound_access = outbound
    monkeypatch.setattr(enforce, "load_caller", AsyncMock())
    monkeypatch.setattr(
        solution_scope, "get_active_solution", AsyncMock(return_value=target)
    )
    runtime = SimpleNamespace(
        solution_id=target.id, sdk_source_hashes=target.sdk_source_hashes
    )
    scope = await module_scope_for_principal(
        MagicMock(),
        SimpleNamespace(runtime_authority=runtime),
        solution_id=uuid4(),
        global_repo_access=not outbound,
    )
    assert scope.solution_id == str(target.id)
    assert scope.global_repo_access is outbound


def test_import_rejects_changed_target_source_and_shared_substitution(monkeypatch):
    sid = str(uuid4())
    imports.set_solution_context(sid, True, source_hashes={"modules/records.py": "old"})
    try:
        monkeypatch.setattr(imports, "_get_engine_client", object)
        result = imports.ModuleResolution(
            kind="module",
            path="modules/records.py",
            content="new",
            storage_path=f"_solutions/{sid}/modules/records.py",
        )
        for path in [result.storage_path, "modules/records.py"]:
            monkeypatch.setattr(
                imports,
                "_resolve_via_engine_transport",
                lambda *_: replace(result, storage_path=path),
            )
            with pytest.raises(ImportError, match="source changed"):
                imports.resolve_module_sync("modules.records")
    finally:
        imports.clear_solution_context()


async def test_grant_preserves_workflow_powers_and_identity_and_rechecks_install(
    monkeypatch,
):
    from src.core.principal import UserPrincipal
    from src.services.authorization.runtime import RuntimeAuthority

    target = _install()
    actor, original, eid = uuid4(), uuid4(), uuid4()
    authority = RuntimeAuthority(
        kind="workflow_execution",
        credential_id=eid,
        run_user=MagicMock(user_id=original),
        powers=MagicMock(),
        acting_user_id=actor,
        organization_id=uuid4(),
        workflow_id=uuid4(),
        started_by_user_id=original,
        root_execution_id=eid,
        solution_id=uuid4(),
    )
    user = UserPrincipal(
        user_id=actor,
        email="actor@example.test",
        organization_id=authority.organization_id,
        runtime_authority=authority,
    )
    grant = sdk.Grant(
        execution_id=eid,
        target=target.id,
        generation=target.updated_at.isoformat(),
        chain=(target.id,),
        module="records",
        function="upsert",
    )
    db = MagicMock(get=AsyncMock(return_value=target))
    monkeypatch.setattr(sdk, "_get_grant", AsyncMock(return_value=grant))
    monkeypatch.setattr(sdk, "load_runtime_principal", AsyncMock(return_value=user))
    monkeypatch.setattr(
        sdk, "user_reach", lambda _: SimpleNamespace(covers=lambda _: True)
    )
    scoped = await sdk.authenticate_export(db, "opaque")
    assert scoped == replace(
        user,
        engine_solution_id=str(target.id),
        runtime_authority=replace(
            authority,
            solution_id=target.id,
            solution_active=True,
            sdk_source_hashes=target.sdk_source_hashes,
        ),
    )
    target.allow_sdk_access = False
    assert await sdk.authenticate_export(db, "opaque") is None
    target.allow_sdk_access = True
    target.updated_at = datetime.now(timezone.utc)
    assert await sdk.authenticate_export(db, "opaque") is None


@pytest.mark.parametrize("recursive", [True, False])
async def test_recursive_calls_and_redeployment_fail_closed(
    caller, monkeypatch, recursive
):
    target = _install()
    caller.runtime_authority.solution_id = target.id if recursive else None
    monkeypatch.setattr(sdk, "resolve_export", AsyncMock(return_value=(target, {})))
    call = sdk.Invocation(module_name="docs", module="records", function="upsert")
    info = SimpleNamespace(sdk_bindings={(target.id,): (target.id, "old")})
    with pytest.raises(HTTPException) as exc:
        await sdk._authorize(MagicMock(), caller, info, call, None)
    assert exc.value.status_code == 409
    assert ("Recursive" in exc.value.detail) is recursive


async def test_cached_grants_are_signed_expiring_and_bound_to_one_call(monkeypatch):
    target = uuid4()
    grant = sdk.Grant(
        execution_id=uuid4(), target=target, generation="v1", chain=(target,),
        module="records", function="upsert",
    )
    redis = MagicMock()
    read = redis.return_value.__aenter__.return_value.get = AsyncMock()
    monkeypatch.setattr(sdk, "get_redis", redis)
    key = sdk._key("first")
    read.return_value = sdk._sign_grant(key, grant, 60)
    assert await sdk._get_grant("first") == grant
    assert await sdk._get_grant("other") is None
    read.return_value = grant.model_dump_json()
    assert await sdk._get_grant("first") is None
    read.return_value = sdk._sign_grant(key, grant, -60)
    assert await sdk._get_grant("first") is None
