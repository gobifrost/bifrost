"""Unit tests for `src.services.role_permissions`.

Covers vocabulary validation, get/set round-trip, builtin-role immutability,
and the Platform Admin wildcard.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from pydantic import ValidationError

from shared.builtin_roles import PLATFORM_ADMIN_ROLE_ID, USER_ROLE_ID, WILDCARD_PERMISSION
from src.models.contracts.permissions import DECRYPT_PERMISSION
from src.models.contracts.role_assignments import RolePermissionsUpdate
from src.services.permission_catalog import build_catalog
from src.services.role_permissions import (
    RolePermissionError,
    get_role_permissions,
    grantable_permissions,
    identity_permissions,
    replace_identity_permissions,
    role_has_permission,
    runtime_permissions,
    set_role_permissions,
    validate_permission,
)
from tests.helpers.authorization import admin_caller


def test_grantable_permissions_cover_the_catalog_and_legacy_vocabularies():
    catalog = {
        f"{entry.domain}.{action}" for entry in build_catalog() for action in entry.actions
    }
    grants = set(grantable_permissions())

    assert grants == catalog - {WILDCARD_PERMISSION, DECRYPT_PERMISSION}
    assert set(identity_permissions()) <= grants
    assert set(runtime_permissions()) <= grants
    assert {WILDCARD_PERMISSION, DECRYPT_PERMISSION}.isdisjoint(grants)


@pytest.mark.parametrize(
    "payload",
    [{}, {"runtime_permissions": []}, {"grants": [], "permissions": []},
     {"grants": [], "runtime_permissions": []}],
)
def test_permission_update_requires_one_replacement_mode(payload):
    with pytest.raises(ValidationError, match="Supply grants or permissions"):
        RolePermissionsUpdate.model_validate(payload)


def test_validate_permission_accepts_known_domain_and_action():
    validate_permission("agents.read")
    validate_permission("workflows.readwrite")
    validate_permission("workflows.execute")


def test_validate_permission_accepts_extended_suffix_and_identity_domains():
    validate_permission("agents.read.all")
    validate_permission("userlifecycle.readwrite")
    validate_permission("roleassignments.readwrite")
    validate_permission("secrets.read")


def test_validate_permission_rejects_a_bare_extended_suffix():
    with pytest.raises(RolePermissionError) as exc_info:
        validate_permission("apps.all")
    assert exc_info.value.status_code == 422


def test_validate_permission_rejects_unknown_domain():
    with pytest.raises(RolePermissionError) as exc_info:
        validate_permission("not_a_domain.read")
    assert exc_info.value.status_code == 422


def test_validate_permission_rejects_bad_action():
    with pytest.raises(RolePermissionError) as exc_info:
        validate_permission("agents.delete")
    assert exc_info.value.status_code == 422


def test_validate_permission_rejects_missing_dot():
    with pytest.raises(RolePermissionError):
        validate_permission("agentsread")


@pytest.mark.asyncio
async def test_platform_admin_holds_the_wildcard_as_a_stored_row(db_session):
    perms = await get_role_permissions(db_session, role_id=PLATFORM_ADMIN_ROLE_ID)
    assert perms == frozenset({WILDCARD_PERMISSION})


@pytest.mark.asyncio
async def test_platform_admin_cannot_be_modified(db_session):
    with pytest.raises(RolePermissionError) as exc_info:
        await set_role_permissions(
            db_session, role_id=PLATFORM_ADMIN_ROLE_ID, permissions=frozenset({"agents.read"})
        )
    assert exc_info.value.status_code == 409


@pytest.mark.asyncio
async def test_user_base_role_cannot_be_modified(db_session):
    with pytest.raises(RolePermissionError) as exc_info:
        await set_role_permissions(
            db_session, role_id=USER_ROLE_ID, permissions=frozenset({"agents.read"})
        )
    assert exc_info.value.status_code == 409


async def _seed_role(db_session):
    from src.models.orm.users import Role

    role = Role(name=f"custom-{uuid4().hex[:8]}", created_by="test")
    db_session.add(role)
    await db_session.flush()
    return role


@pytest.mark.asyncio
async def test_set_and_get_round_trip_for_custom_role(db_session):
    role = await _seed_role(db_session)
    await set_role_permissions(
        db_session, role_id=role.id, permissions=frozenset({"agents.read", "forms.readwrite"})
    )
    perms = await get_role_permissions(db_session, role_id=role.id)
    assert perms == frozenset({"agents.read", "forms.readwrite"})


@pytest.mark.asyncio
async def test_set_replaces_wholesale(db_session):
    role = await _seed_role(db_session)
    await set_role_permissions(db_session, role_id=role.id, permissions=frozenset({"agents.read"}))
    await set_role_permissions(db_session, role_id=role.id, permissions=frozenset({"forms.read"}))
    perms = await get_role_permissions(db_session, role_id=role.id)
    assert perms == frozenset({"forms.read"})


@pytest.mark.asyncio
async def test_set_validates_every_permission(db_session):
    role = await _seed_role(db_session)
    with pytest.raises(RolePermissionError):
        await set_role_permissions(
            db_session, role_id=role.id, permissions=frozenset({"bogus.read"})
        )


@pytest.mark.asyncio
async def test_role_has_permission_true_for_the_wildcard_except_secrets(db_session):
    assert await role_has_permission(
        db_session, role_ids=[PLATFORM_ADMIN_ROLE_ID], permission="agents.readwrite"
    )
    assert not await role_has_permission(
        db_session, role_ids=[PLATFORM_ADMIN_ROLE_ID], permission="secrets.read"
    )


def test_no_role_can_be_given_the_wildcard():
    with pytest.raises(RolePermissionError) as exc_info:
        validate_permission(WILDCARD_PERMISSION)
    assert exc_info.value.status_code == 422


@pytest.mark.asyncio
async def test_a_custom_role_cannot_be_given_the_wildcard(db_session):
    role = await _seed_role(db_session)
    with pytest.raises(RolePermissionError) as exc_info:
        await set_role_permissions(
            db_session, role_id=role.id, permissions=frozenset({WILDCARD_PERMISSION})
        )
    assert exc_info.value.status_code == 422
    with pytest.raises(RolePermissionError) as exc_info:
        await replace_identity_permissions(
            db_session, caller=admin_caller(), role_id=role.id, permissions=[WILDCARD_PERMISSION]
        )
    assert exc_info.value.status_code == 422
    assert await get_role_permissions(db_session, role_id=role.id) == frozenset()


@pytest.mark.asyncio
async def test_role_has_permission_checks_across_multiple_roles(db_session):
    role = await _seed_role(db_session)
    other = await _seed_role(db_session)
    await set_role_permissions(db_session, role_id=role.id, permissions=frozenset({"agents.readwrite"}))

    assert await role_has_permission(
        db_session, role_ids=[other.id, role.id], permission="agents.readwrite"
    )
    assert not await role_has_permission(
        db_session, role_ids=[other.id], permission="agents.readwrite"
    )


@pytest.mark.asyncio
async def test_role_has_permission_false_for_empty_role_list(db_session):
    assert not await role_has_permission(db_session, role_ids=[], permission="agents.read")


@pytest.mark.asyncio
async def test_grants_replace_the_full_editable_set(db_session):
    role = await _seed_role(db_session)
    await set_role_permissions(
        db_session, role_id=role.id, permissions=frozenset({"agents.execute", "users.read"})
    )

    described = await replace_identity_permissions(
        db_session, caller=_role_manager_caller(), role_id=role.id, grants=["workflows.readwrite"]
    )

    assert await get_role_permissions(db_session, role_id=role.id) == {"workflows.readwrite"}
    assert any(
        item.permission == "workflows.readwrite" and item.editable
        for item in described.grantable_permissions
    )


@pytest.mark.asyncio
async def test_grants_keep_existing_decryption_access_read_only(db_session):
    role = await _seed_role(db_session)
    await set_role_permissions(
        db_session, role_id=role.id, permissions=frozenset({DECRYPT_PERMISSION})
    )

    described = await replace_identity_permissions(
        db_session, caller=admin_caller(), role_id=role.id, grants=[]
    )

    assert [(item.permission, item.editable) for item in described.permissions] == [
        (DECRYPT_PERMISSION, False)
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("permission", [WILDCARD_PERMISSION, DECRYPT_PERMISSION])
async def test_grants_reject_reserved_permissions(db_session, permission):
    role = await _seed_role(db_session)
    with pytest.raises(RolePermissionError) as exc_info:
        await replace_identity_permissions(
            db_session, caller=admin_caller(), role_id=role.id, grants=[permission]
        )
    assert exc_info.value.status_code == 422


@pytest.mark.asyncio
async def test_impersonate_users_is_editable_on_a_custom_role_and_flagged_privileged(db_session):
    role = await _seed_role(db_session)

    described = await replace_identity_permissions(
        db_session, caller=admin_caller(), role_id=role.id, permissions=["users.impersonate"]
    )

    held = {item.permission: item for item in described.permissions}
    offered = {item.permission: item for item in described.identity_permissions}
    assert (held["users.impersonate"].editable, held["users.impersonate"].privileged) == (True, True)
    assert (offered["users.impersonate"].editable, offered["users.impersonate"].privileged) == (True, True)


@pytest.mark.asyncio
async def test_custom_base_role_can_keep_user_capabilities_without_chat(db_session):
    from shared.builtin_roles import USER_BASE_PERMISSIONS

    role = await _seed_role(db_session)
    wanted = USER_BASE_PERMISSIONS - {"chat.execute"}
    described = await replace_identity_permissions(
        db_session, caller=admin_caller(), role_id=role.id,
        permissions=[], runtime_permissions=sorted(wanted),
    )
    assert {item.permission for item in described.permissions} == wanted
    assert any(item.permission == "chat.execute" and item.editable for item in described.runtime_permissions)


@pytest.mark.asyncio
async def test_identity_permission_edit_retains_runtime_permissions_when_not_supplied(db_session):
    role = await _seed_role(db_session)
    await set_role_permissions(db_session, role_id=role.id, permissions=frozenset({"chat.execute"}))
    await replace_identity_permissions(
        db_session, caller=admin_caller(), role_id=role.id, permissions=["users.read"],
    )
    assert await get_role_permissions(db_session, role_id=role.id) == {"chat.execute", "users.read"}


@pytest.mark.asyncio
async def test_permission_editor_lists_inherited_permissions_separately(db_session):
    from src.models.orm.users import RoleInclusion
    from src.services.role_permissions import describe_role_permissions

    parent, included = await _seed_role(db_session), await _seed_role(db_session)
    await set_role_permissions(
        db_session, role_id=included.id, permissions=frozenset({"agents.read"})
    )
    db_session.add(RoleInclusion(role_id=parent.id, included_role_id=included.id))
    await db_session.flush()

    described = await describe_role_permissions(db_session, role_id=parent.id)
    assert described.permissions == []
    assert [(item.permission, item.editable) for item in described.inherited_permissions] == [
        ("agents.read", False)
    ]


@pytest.mark.asyncio
async def test_runtime_permission_edit_rejects_non_runtime_grants(db_session):
    role = await _seed_role(db_session)
    with pytest.raises(RolePermissionError, match="not an editable runtime permission"):
        await replace_identity_permissions(
            db_session, caller=admin_caller(), role_id=role.id, permissions=[],
            runtime_permissions=["roles.readwrite"],
        )
    assert await get_role_permissions(db_session, role_id=role.id) == set()


def _role_manager_caller():
    """A caller who can manage roles but holds no privileged access."""
    from src.core.principal import UserPrincipal
    from src.services.authorization.context import (
        AuthorizationContext,
        Boundary,
        BoundaryKind,
        RoleGrant,
    )
    from src.services.authorization.enforce import Caller

    principal = UserPrincipal(
        user_id=uuid4(),
        email="roles@example.com",
        organization_id=None,
        name="Role Manager",
        is_superuser=False,
        is_verified=True,
    )
    return Caller(
        principal,
        AuthorizationContext(
            user_id=principal.user_id,
            home_organization_id=None,
            base_role_id=USER_ROLE_ID,
            is_external=False,
            base_permissions=frozenset(),
            role_grants=(
                RoleGrant(
                    uuid4(),
                    frozenset({"roles.readwrite"}),
                    (Boundary(BoundaryKind.PLATFORM),),
                ),
            ),
        ),
    )


@pytest.mark.asyncio
async def test_editing_a_role_included_by_a_privileged_role_requires_privileged_access(db_session):
    from src.models.orm.users import RoleInclusion

    privileged, included = await _seed_role(db_session), await _seed_role(db_session)
    await set_role_permissions(
        db_session, role_id=privileged.id, permissions=frozenset({"users.impersonate"})
    )
    db_session.add(RoleInclusion(role_id=privileged.id, included_role_id=included.id))
    await db_session.flush()

    with pytest.raises(RolePermissionError) as exc_info:
        await replace_identity_permissions(
            db_session, caller=_role_manager_caller(), role_id=included.id,
            permissions=["users.read"],
        )
    assert exc_info.value.status_code == 403
    assert await get_role_permissions(db_session, role_id=included.id) == set()


@pytest.mark.asyncio
async def test_editing_an_ordinary_role_needs_only_role_management(db_session):
    role = await _seed_role(db_session)
    await replace_identity_permissions(
        db_session, caller=_role_manager_caller(), role_id=role.id, permissions=["users.read"],
    )
    assert await get_role_permissions(db_session, role_id=role.id) == {"users.read"}
