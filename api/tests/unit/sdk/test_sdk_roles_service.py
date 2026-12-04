"""Service unit tests + router thin-boundary tests for role operations.

The business behavior behind the nine ``api/bifrost/roles.py`` SDK
methods (``create``, ``get``, ``list``, ``update``, ``delete``,
``list_users``, ``list_forms``, ``assign_users``, ``assign_forms``)
lives in ``shared.sdk_roles``; the HTTP handlers in
``api/src/routers/roles.py`` are thin delegates. These tests pin:

- the service against a real DB: success paths, 404 precedence,
  assignment transaction behavior (email fallback, unknown-skip,
  idempotent re-assign), and the historical quirks (no 404 on empty
  assignment listings, ``ValueError`` on a malformed form id, no
  consumer counts on update);
- the router boundary with the service mocked: delegation arguments,
  ``RoleServiceError`` -> ``HTTPException`` mapping, the
  ``X-Total-Count`` header, and that guard 409s propagate unchanged.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException, Response

from shared.sdk_roles import RoleServiceError
from src.services.authorization.reach import EVERYTHING
from tests.helpers.authorization import admin_caller


def _stub_user(email: str = "admin@test.local"):
    return SimpleNamespace(email=email)


async def _seed_org(db_session):
    from src.models.orm.organizations import Organization as OrganizationModel

    row = OrganizationModel(
        name=f"sdk-roles-org-{uuid4().hex[:8]}",
        is_active=True,
        created_by="sdk-roles-test",
    )
    db_session.add(row)
    await db_session.flush()
    return row


async def _seed_user(db_session, *, email: str | None = None, name: str = "Seed User"):
    from src.models import User as UserORM

    org = await _seed_org(db_session)
    row = UserORM(
        email=email or f"seed-{uuid4().hex[:8]}@test.local",
        name=name,
        organization_id=org.id,
    )
    db_session.add(row)
    await db_session.flush()
    return row


async def _seed_form(db_session, *, name: str | None = None):
    from src.models import Form as FormORM

    row = FormORM(
        name=name or f"seed-form-{uuid4().hex[:8]}",
        created_by="seed@test.local",
    )
    db_session.add(row)
    await db_session.flush()
    return row


@pytest.mark.asyncio
class TestRoleService:
    async def test_create_get_round_trip(self, db_session):
        from shared.sdk_roles import create_role, get_role

        created = await create_role(
            db_session, caller=admin_caller(),
            name="Tech",
            description="Technicians",
            actor_email="admin@test.local",
        )
        assert created.name == "Tech"
        assert created.description == "Technicians"
        assert created.created_by == "admin@test.local"
        assert created.consumer_counts is not None
        assert created.consumer_counts.users == 0

        fetched = await get_role(db_session, caller=admin_caller(), role_id=created.id)
        assert fetched.id == created.id
        assert fetched.name == "Tech"

    async def test_get_missing_raises_404(self, db_session):
        from shared.sdk_roles import get_role

        with pytest.raises(RoleServiceError) as exc_info:
            await get_role(db_session, caller=admin_caller(), role_id=uuid4())
        assert exc_info.value.status_code == 404
        assert exc_info.value.detail == "Role not found"

    async def test_list_search_sort_pagination(self, db_session):
        from shared.sdk_roles import create_role, list_roles

        tag = uuid4().hex[:8]
        await create_role(
            db_session, caller=admin_caller(), name=f"Zulu {tag}", description=None,
            actor_email="a@t.local",
        )
        await create_role(
            db_session, caller=admin_caller(), name=f"Alpha {tag}", description="findme",
            actor_email="a@t.local",
        )

        items, total = await list_roles(db_session, caller=admin_caller(), search=tag)
        assert total == 2
        assert [r.name for r in items] == [f"Alpha {tag}", f"Zulu {tag}"]

        items, total = await list_roles(
            db_session, caller=admin_caller(), search="findme", limit=1, offset=0
        )
        assert total == 1
        assert items[0].name == f"Alpha {tag}"

        items, total = await list_roles(
            db_session, caller=admin_caller(), search=tag, limit=1, offset=1
        )
        assert total == 2
        assert [r.name for r in items] == [f"Zulu {tag}"]

    async def test_update_partial_and_404(self, db_session):
        from shared.sdk_roles import create_role, update_role

        created = await create_role(
            db_session, caller=admin_caller(), name="Before", description="d",
            actor_email="a@t.local",
        )
        updated = await update_role(
            db_session, role_id=created.id, description="after",
            actor_email="a@t.local",
        )
        assert updated.name == "Before"
        assert updated.description == "after"
        # Historical quirk: single-role update carries no consumer counts.
        assert updated.consumer_counts is None

        with pytest.raises(RoleServiceError) as exc_info:
            await update_role(
                db_session, role_id=uuid4(), name="x", actor_email="a@t.local"
            )
        assert exc_info.value.status_code == 404

    async def test_delete_removes_and_404s(self, db_session):
        from shared.sdk_roles import create_role, delete_role, get_role

        created = await create_role(
            db_session, caller=admin_caller(), name="Gone", description=None,
            actor_email="a@t.local",
        )
        assert await delete_role(db_session, role_id=created.id) == "Gone"
        with pytest.raises(RoleServiceError) as exc_info:
            await get_role(db_session, caller=admin_caller(), role_id=created.id)
        assert exc_info.value.status_code == 404

        with pytest.raises(RoleServiceError) as exc_info:
            await delete_role(db_session, role_id=uuid4())
        assert exc_info.value.status_code == 404

    async def test_assign_users_id_uuid_email_and_unknown(self, db_session):
        from shared.sdk_roles import (
            assign_users_to_role,
            create_role,
            list_role_users,
        )

        role = await create_role(
            db_session, caller=admin_caller(), name="Crew", description=None,
            actor_email="a@t.local",
        )
        u1 = await _seed_user(db_session)
        u2 = await _seed_user(db_session)

        await assign_users_to_role(
            db_session,
            admin_caller(),
            role_id=role.id,
            user_ids=[str(u1.id), u2.email, "nobody@test.local"],
        )
        listed = await list_role_users(db_session, role_id=role.id, reach=EVERYTHING)
        assert sorted(listed.user_ids) == sorted([str(u1.id), str(u2.id)])
        assert listed.total == 2

        # Idempotent re-assign: no duplicates.
        await assign_users_to_role(
            db_session,
            admin_caller(),
            role_id=role.id,
            user_ids=[str(u1.id), u2.email],
        )
        listed = await list_role_users(db_session, role_id=role.id, reach=EVERYTHING)
        assert listed.total == 2

    async def test_assign_users_refuses_system_account(self, db_session):
        from src.core.constants import SYSTEM_USER_ID
        from shared.sdk_roles import assign_users_to_role, create_role, list_role_users

        role = await create_role(
            db_session, caller=admin_caller(), name="Crew", description=None,
            actor_email="a@t.local",
        )

        with pytest.raises(RoleServiceError) as exc_info:
            await assign_users_to_role(
                db_session,
                admin_caller(),
                role_id=role.id,
                user_ids=[SYSTEM_USER_ID],
            )
        assert exc_info.value.status_code == 422
        assert "system account" in exc_info.value.detail.lower()

        listed = await list_role_users(db_session, role_id=role.id, reach=EVERYTHING)
        assert listed.total == 0

    async def test_lists_a_builtin_role_s_holders_with_where_it_applies(self, db_session):
        from shared.builtin_roles import PLATFORM_OPERATOR_ROLE_ID
        from shared.sdk_roles import list_role_users
        from src.core.constants import PROVIDER_ORG_ID
        from src.models.contracts.role_assignments import UserRoleAssignmentsUpdate
        from src.services.user_role_assignments import replace_role_assignments

        holder = await _seed_user(db_session)
        holder.organization_id = PROVIDER_ORG_ID
        customer = await _seed_org(db_session)
        await db_session.flush()
        await replace_role_assignments(
            db_session,
            admin_caller(),
            user_id=holder.id,
            request=UserRoleAssignmentsUpdate.model_validate(
                {
                    "base_role_id": holder.base_role_id,
                    "additional": [
                        {
                            "role_id": PLATFORM_OPERATOR_ROLE_ID,
                            "boundaries": [
                                {"kind": "managed_organizations"},
                                {"kind": "organization", "organization_id": str(customer.id)},
                            ],
                        }
                    ],
                }
            ),
        )

        listed = await list_role_users(
            db_session, role_id=PLATFORM_OPERATOR_ROLE_ID, reach=EVERYTHING
        )
        (row,) = [user for user in listed.users if user.id == holder.id]
        assert [(b.kind, b.organization_id, b.organization_name) for b in row.boundaries] == [
            ("managed_organizations", None, None),
            ("organization", customer.id, customer.name),
        ]

    async def test_lists_identities_by_kind(self, db_session):
        from shared.sdk_roles import assign_users_to_role, create_role, list_role_users

        role = await create_role(db_session, caller=admin_caller(), name="Crew", description=None, actor_email="a@t.local")
        person = await _seed_user(db_session)
        identity = await _seed_user(db_session, name="Fleet Reporting")
        identity.identity_kind = "custom"
        await db_session.flush()
        await assign_users_to_role(
            db_session, admin_caller(), role_id=role.id, user_ids=[str(person.id), str(identity.id)]
        )

        listed = await list_role_users(db_session, role_id=role.id, reach=EVERYTHING)

        kinds = {user.id: user.identity_kind for user in listed.users}
        assert kinds == {person.id: None, identity.id: "custom"}

    async def test_list_users_unknown_role_is_empty_not_404(self, db_session):
        from shared.sdk_roles import list_role_users

        listed = await list_role_users(db_session, role_id=uuid4(), reach=EVERYTHING)
        assert listed.user_ids == []
        assert listed.total == 0

    async def test_assign_forms_success_and_idempotent(self, db_session):
        from shared.sdk_roles import (
            assign_forms_to_role,
            create_role,
            list_role_forms,
        )

        role = await create_role(
            db_session, caller=admin_caller(), name="Forms", description=None,
            actor_email="a@t.local",
        )
        form = await _seed_form(db_session)

        await assign_forms_to_role(
            db_session, role_id=role.id, form_ids=[str(form.id)],
            actor_email="a@t.local",
        )
        assert (await list_role_forms(db_session, role_id=role.id)).form_ids == [
            str(form.id)
        ]

        await assign_forms_to_role(
            db_session, role_id=role.id, form_ids=[str(form.id)],
            actor_email="a@t.local",
        )
        assert (await list_role_forms(db_session, role_id=role.id)).form_ids == [
            str(form.id)
        ]

    async def test_assign_forms_missing_form_404(self, db_session):
        from shared.sdk_roles import assign_forms_to_role, create_role

        role = await create_role(
            db_session, caller=admin_caller(), name="Forms404", description=None,
            actor_email="a@t.local",
        )
        missing = str(uuid4())
        with pytest.raises(RoleServiceError) as exc_info:
            await assign_forms_to_role(
                db_session, role_id=role.id, form_ids=[missing],
                actor_email="a@t.local",
            )
        assert exc_info.value.status_code == 404
        assert exc_info.value.detail == f"Form with ID '{missing}' not found"

    async def test_assign_forms_malformed_id_raises_value_error(self, db_session):
        """Historical behavior: a non-UUID form id raises ValueError."""
        from shared.sdk_roles import assign_forms_to_role, create_role

        role = await create_role(
            db_session, caller=admin_caller(), name="FormsBad", description=None,
            actor_email="a@t.local",
        )
        with pytest.raises(ValueError):
            await assign_forms_to_role(
                db_session, role_id=role.id, form_ids=["not-a-uuid"],
                actor_email="a@t.local",
            )

    async def test_list_forms_unknown_role_is_empty_not_404(self, db_session):
        from shared.sdk_roles import list_role_forms

        assert (await list_role_forms(db_session, role_id=uuid4())).form_ids == []


@pytest.fixture
def router_admin():
    from tests.helpers.authorization import handlers_as

    with handlers_as(admin_caller(), "src.routers.roles") as caller:
        yield caller


@pytest.mark.asyncio
@pytest.mark.usefixtures("router_admin")
class TestRolesRouterBoundary:
    """Handlers delegate to ``shared.sdk_roles`` and map its errors."""

    async def test_list_sets_total_header(self):
        from src.models import RolePublic
        from src.routers.roles import list_roles

        role_id = uuid4()
        public = RolePublic(
            id=role_id, name="R", description=None,
            created_by="a@t.local", created_at="2026-01-01T00:00:00+00:00",
            updated_at="2026-01-01T00:00:00+00:00",
        )
        response = Response()
        with patch(
            "shared.sdk_roles.list_roles",
            new=AsyncMock(return_value=([public], 7)),
        ) as mock_list:
            items = await list_roles(
                _stub_user(), AsyncMock(), response,
                search="R", include_builtin=False, sort_by="name", sort_direction="asc",
                limit=None, offset=0,
            )
        assert items == [public]
        assert response.headers["X-Total-Count"] == "7"
        mock_list.assert_awaited_once()
        kwargs = mock_list.call_args[1]
        assert kwargs == {
            "caller": kwargs["caller"],
            "search": "R", "sort_by": "name", "sort_direction": "asc",
            "limit": None, "offset": 0, "include_builtin": False,
            "include_counts": True,
        }

    async def test_create_delegates_and_maps_404(self):
        from src.models import RoleCreate
        from src.routers.roles import create_role

        request = RoleCreate(name="N", description="D")
        with patch(
            "shared.sdk_roles.create_role", new=AsyncMock(return_value="ROLE")
        ) as mock_create:
            result = await create_role(request, _stub_user("me@t.local"), AsyncMock())
        assert result == "ROLE"
        kwargs = mock_create.call_args[1]
        assert kwargs == {
            "caller": kwargs["caller"],
            "name": "N", "description": "D",
            "actor_email": "me@t.local",
        }

        with patch(
            "shared.sdk_roles.create_role",
            new=AsyncMock(side_effect=RoleServiceError(404, "Role not found")),
        ):
            with pytest.raises(HTTPException) as exc_info:
                await create_role(request, _stub_user(), AsyncMock())
        assert exc_info.value.status_code == 404
        assert exc_info.value.detail == "Role not found"

    async def test_get_maps_404(self):
        from src.routers.roles import get_role

        role_id = uuid4()
        with patch(
            "shared.sdk_roles.get_role", new=AsyncMock(return_value="ROLE")
        ) as mock_get:
            assert (
                await get_role(role_id, _stub_user(), AsyncMock(), include_builtin=False)
                == "ROLE"
            )
        mock_get.assert_awaited_once()
        kwargs = mock_get.call_args[1]
        assert kwargs == {
            "caller": kwargs["caller"],
            "role_id": role_id,
            "include_counts": True,
            "include_builtin": False,
        }

        with patch(
            "shared.sdk_roles.get_role",
            new=AsyncMock(side_effect=RoleServiceError(404, "Role not found")),
        ):
            with pytest.raises(HTTPException) as exc_info:
                await get_role(role_id, _stub_user(), AsyncMock(), include_builtin=False)
        assert exc_info.value.status_code == 404

    async def test_update_delegates_partial_fields(self):
        from src.models import RoleUpdate
        from src.routers.roles import update_role

        role_id = uuid4()
        request = RoleUpdate(description="new")
        with patch(
            "shared.sdk_roles.update_role", new=AsyncMock(return_value="ROLE")
        ) as mock_update:
            assert await update_role(role_id, request, _stub_user(), AsyncMock()) == "ROLE"
        kwargs = mock_update.call_args[1]
        assert kwargs["role_id"] == role_id
        assert kwargs["name"] is None
        assert kwargs["description"] == "new"

    async def test_delete_maps_404_but_lets_guard_409_through(self):
        from src.routers.roles import delete_role

        role_id = uuid4()
        with patch(
            "shared.sdk_roles.delete_role", new=AsyncMock(return_value="N")
        ):
            assert await delete_role(role_id, _stub_user(), AsyncMock()) is None

        with patch(
            "shared.sdk_roles.delete_role",
            new=AsyncMock(side_effect=RoleServiceError(404, "Role not found")),
        ):
            with pytest.raises(HTTPException) as exc_info:
                await delete_role(role_id, _stub_user(), AsyncMock())
        assert exc_info.value.status_code == 404

        guard_409 = HTTPException(status_code=409, detail="locked")
        with patch(
            "shared.sdk_roles.delete_role",
            new=AsyncMock(side_effect=guard_409),
        ):
            with pytest.raises(HTTPException) as exc_info:
                await delete_role(role_id, _stub_user(), AsyncMock())
        assert exc_info.value.status_code == 409

    async def test_assign_users_delegates(self, router_admin):
        from src.models import AssignUsersToRoleRequest
        from src.routers.roles import assign_users_to_role

        role_id = uuid4()
        request = AssignUsersToRoleRequest(user_ids=["u1"])
        with patch(
            "shared.sdk_roles.assign_users_to_role", new=AsyncMock(return_value=[])
        ) as mock_assign, patch("shared.sdk_roles.invalidate_role_membership_caches", new_callable=AsyncMock):
            assert (
                await assign_users_to_role(role_id, request, _stub_user("m@t.local"), AsyncMock())
                is None
            )
        assert mock_assign.call_args[0][1] is router_admin
        kwargs = mock_assign.call_args[1]
        assert kwargs == {"role_id": role_id, "user_ids": ["u1"]}

    @pytest.mark.parametrize("operation", ["assign", "remove", "bulk_remove"])
    async def test_role_membership_commits_before_cache_failure(
        self, async_engine, router_admin, operation
    ):
        from sqlalchemy.ext.asyncio import AsyncSession

        from shared.sdk_roles import assign_users_to_role, create_role, list_role_users
        from src.models import AssignUsersToRoleRequest, UnassignUsersFromRoleRequest
        from src.routers import roles

        async with async_engine.connect() as connection, connection.begin() as transaction:
            async with AsyncSession(
                connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
            ) as session:
                role = await create_role(
                    session, caller=router_admin, name="Cache order", description=None,
                    actor_email="a@t.local",
                )
                user_id = str((await _seed_user(session)).id)
                if operation != "assign":
                    await assign_users_to_role(
                        session, router_admin, role_id=role.id, user_ids=[user_id]
                    )

                transactions_at_eviction = []

                async def fail_delete(key):
                    transactions_at_eviction.append(session.in_transaction())
                    raise ConnectionError(f"Cannot delete {key}")

                redis = AsyncMock(delete=AsyncMock(side_effect=fail_delete))
                with (
                    patch("src.core.cache.invalidation.get_shared_redis", return_value=redis),
                    patch("shared.role_cache.get_shared_redis", return_value=redis),
                ):
                    if operation == "assign":
                        await roles.assign_users_to_role(
                            role.id, AssignUsersToRoleRequest(user_ids=[user_id]),
                            _stub_user(), session,
                        )
                    elif operation == "remove":
                        await roles.remove_user_from_role(role.id, user_id, _stub_user(), session)
                    else:
                        await roles.bulk_unassign_users(
                            role.id, UnassignUsersFromRoleRequest(user_ids=[user_id]),
                            _stub_user(), session,
                        )

                assert transactions_at_eviction == [False, False]
                listed = await list_role_users(session, role_id=role.id, reach=EVERYTHING)
                assert listed.user_ids == ([user_id] if operation == "assign" else [])
            await transaction.rollback()

    async def test_list_users_delegates(self):
        from src.routers.roles import get_role_users

        role_id = uuid4()
        with patch(
            "shared.sdk_roles.list_role_users", new=AsyncMock(return_value="RESP")
        ) as mock_list:
            assert await get_role_users(
                role_id, _stub_user(), AsyncMock(),
                search="s", limit=10, offset=5,
            ) == "RESP"
        kwargs = mock_list.call_args[1]
        assert kwargs == {
            "role_id": role_id, "reach": EVERYTHING, "search": "s", "limit": 10, "offset": 5
        }

    async def test_assign_forms_delegates_and_maps_404(self):
        from src.models import AssignFormsToRoleRequest
        from src.routers.roles import assign_forms_to_role

        role_id = uuid4()
        request = AssignFormsToRoleRequest(form_ids=[str(uuid4())])
        with patch(
            "shared.sdk_roles.assign_forms_to_role", new=AsyncMock()
        ) as mock_assign:
            assert (
                await assign_forms_to_role(role_id, request, _stub_user(), AsyncMock())
                is None
            )
        assert mock_assign.call_args[1]["role_id"] == role_id

        with patch(
            "shared.sdk_roles.assign_forms_to_role",
            new=AsyncMock(side_effect=RoleServiceError(404, "missing")),
        ):
            with pytest.raises(HTTPException) as exc_info:
                await assign_forms_to_role(role_id, request, _stub_user(), AsyncMock())
        assert exc_info.value.status_code == 404

    async def test_list_forms_delegates(self):
        from src.routers.roles import get_role_forms

        role_id = uuid4()
        with patch(
            "shared.sdk_roles.list_role_bound_resource_ids", new=AsyncMock(return_value=["form-id"])
        ) as mock_list:
            response = await get_role_forms(role_id, _stub_user(), AsyncMock())
        mock_list.assert_awaited_once()
        assert response.form_ids == ["form-id"]
        assert mock_list.call_args[1]["role_id"] == role_id


@pytest.mark.asyncio
class TestBuiltinRoleGuards:
    """Builtin roles (Platform Admin, User, Platform Operator, Secrets
    Reader) are hidden
    from list/get and refuse update/delete/assignment (409) — see
    `shared.builtin_roles`. R3a adds their UI; until then no existing
    screen or picker should start showing them."""

    async def test_builtins_hidden_from_list(self, db_session):
        from shared.builtin_roles import BUILTIN_ROLE_IDS
        from shared.sdk_roles import list_roles

        items, _total = await list_roles(db_session, caller=admin_caller())
        ids = {item.id for item in items}
        assert not BUILTIN_ROLE_IDS & ids

    async def test_builtins_listed_on_request_without_counts_for_non_admins(self, db_session):
        from shared.builtin_roles import BUILTIN_ROLE_IDS
        from shared.sdk_roles import list_roles

        items, _total = await list_roles(db_session, caller=admin_caller(), include_builtin=True, include_counts=False)
        assert BUILTIN_ROLE_IDS <= {item.id for item in items}
        assert all(
            item.consumer_counts is None and item.holders is None and item.grants is None and item.placements is None
            for item in items
        )

    async def test_a_builtin_is_found_only_when_asked_for(self, db_session):
        from shared.builtin_roles import PLATFORM_OPERATOR_ROLE_ID
        from shared.sdk_roles import get_role

        with pytest.raises(RoleServiceError) as exc_info:
            await get_role(db_session, caller=admin_caller(), role_id=PLATFORM_OPERATOR_ROLE_ID)
        assert exc_info.value.status_code == 404
        role = await get_role(
            db_session,
            caller=admin_caller(),
            role_id=PLATFORM_OPERATOR_ROLE_ID,
            include_builtin=True,
            include_counts=False,
        )
        assert role.is_builtin and role.consumer_counts is None
        assert role.holders is None and role.grants is None and role.placements is None

    async def test_secrets_reader_is_hidden_and_immutable(self, db_session):
        from shared.builtin_roles import DECRYPTION_ROLE_ID
        from shared.sdk_roles import assign_users_to_role, delete_role, get_role, update_role

        with pytest.raises(RoleServiceError) as exc_info:
            await get_role(db_session, caller=admin_caller(), role_id=DECRYPTION_ROLE_ID)
        assert exc_info.value.status_code == 404
        with pytest.raises(RoleServiceError) as exc_info:
            await update_role(
                db_session, role_id=DECRYPTION_ROLE_ID, name="Renamed", actor_email="a@t.local",
            )
        assert exc_info.value.status_code == 409
        with pytest.raises(RoleServiceError) as exc_info:
            await delete_role(db_session, role_id=DECRYPTION_ROLE_ID)
        assert exc_info.value.status_code == 409
        user = await _seed_user(db_session)
        with pytest.raises(RoleServiceError) as exc_info:
            await assign_users_to_role(
                db_session, admin_caller(), role_id=DECRYPTION_ROLE_ID, user_ids=[str(user.id)]
            )
        assert exc_info.value.status_code == 409

    async def test_builtin_hidden_from_get_404(self, db_session):
        from shared.builtin_roles import USER_ROLE_ID
        from shared.sdk_roles import get_role

        with pytest.raises(RoleServiceError) as exc_info:
            await get_role(db_session, caller=admin_caller(), role_id=USER_ROLE_ID)
        assert exc_info.value.status_code == 404

    async def test_builtin_update_refused(self, db_session):
        from shared.builtin_roles import PLATFORM_ADMIN_ROLE_ID
        from shared.sdk_roles import update_role

        with pytest.raises(RoleServiceError) as exc_info:
            await update_role(
                db_session, role_id=PLATFORM_ADMIN_ROLE_ID, name="Hacked", actor_email="a@t.local",
            )
        assert exc_info.value.status_code == 409

    async def test_builtin_delete_refused(self, db_session):
        from shared.builtin_roles import USER_ROLE_ID
        from shared.sdk_roles import delete_role

        with pytest.raises(RoleServiceError) as exc_info:
            await delete_role(db_session, role_id=USER_ROLE_ID)
        assert exc_info.value.status_code == 409

    async def test_builtin_assign_users_refused(self, db_session):
        from shared.builtin_roles import USER_ROLE_ID
        from shared.sdk_roles import assign_users_to_role

        user = await _seed_user(db_session)
        with pytest.raises(RoleServiceError) as exc_info:
            await assign_users_to_role(
                db_session, admin_caller(), role_id=USER_ROLE_ID, user_ids=[str(user.id)]
            )
        assert exc_info.value.status_code == 409

    async def test_builtin_assign_forms_refused(self, db_session):
        from shared.builtin_roles import PLATFORM_OPERATOR_ROLE_ID
        from shared.sdk_roles import assign_forms_to_role

        form = await _seed_form(db_session)
        with pytest.raises(RoleServiceError) as exc_info:
            await assign_forms_to_role(
                db_session,
                role_id=PLATFORM_OPERATOR_ROLE_ID,
                form_ids=[str(form.id)],
                actor_email="a@t.local",
            )
        assert exc_info.value.status_code == 409
