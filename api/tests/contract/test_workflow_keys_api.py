"""Which workflow a workflow API key opens, checked against real rows."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from src.models.orm.organizations import Organization
from src.models.orm.workflows import Workflow
from src.routers.workflow_keys import validate_workflow_key
from src.services.workflow_keys import generate_workflow_key


async def _organization(db) -> Organization:
    org = Organization(id=uuid4(), name=f"keys-{uuid4().hex[:8]}", created_by="test@example.com")
    db.add(org)
    await db.flush()
    return org


async def _workflow(db, *, organization_id=None, key_hash=None, **columns) -> Workflow:
    name = f"keyed_{uuid4().hex[:8]}"
    workflow = Workflow(
        name=name,
        function_name=name,
        path=f"workflows/{name}.py",
        organization_id=organization_id,
        api_key_hash=key_hash,
        **{"api_key_enabled": key_hash is not None, "is_active": True, **columns},
    )
    db.add(workflow)
    await db.flush()
    return workflow


async def test_key_opens_its_own_workflow_and_records_the_use(db_session):
    raw_key, key_hash = generate_workflow_key()
    workflow = await _workflow(db_session, key_hash=key_hash)

    assert await validate_workflow_key(db_session, raw_key, str(workflow.id)) == (True, workflow.id)
    assert workflow.api_key_last_used_at is not None


async def test_key_does_not_open_another_organizations_workflow(db_session):
    raw_key, key_hash = generate_workflow_key()
    _, other_hash = generate_workflow_key()
    org_a, org_b = await _organization(db_session), await _organization(db_session)
    await _workflow(db_session, organization_id=org_a.id, key_hash=key_hash)
    other = await _workflow(db_session, organization_id=org_b.id, key_hash=other_hash)

    assert await validate_workflow_key(db_session, raw_key, str(other.id)) == (False, None)
    assert other.api_key_last_used_at is None


@pytest.mark.parametrize("columns", [
    pytest.param({"api_key_enabled": False}, id="revoked"),
    pytest.param({"is_active": False}, id="inactive-workflow"),
    pytest.param(
        {"api_key_expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)}, id="expired"
    ),
])
async def test_unusable_key_is_refused(db_session, columns):
    raw_key, key_hash = generate_workflow_key()
    workflow = await _workflow(db_session, key_hash=key_hash, **columns)

    assert await validate_workflow_key(db_session, raw_key, str(workflow.id)) == (False, None)


async def test_malformed_workflow_id_is_refused(db_session):
    raw_key, key_hash = generate_workflow_key()
    await _workflow(db_session, key_hash=key_hash)

    assert await validate_workflow_key(db_session, raw_key, "not-a-uuid") == (False, None)
