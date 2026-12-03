"""Listing a directory filters every path by policy at a fixed query cost."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import event

from shared.file_access import filter_listed_paths
from src.models.orm.file_metadata import FilePolicy
from src.models.orm.organizations import Organization
from src.models.orm.solutions import Solution
from src.services.file_policy_service import FilePolicyService

LOCATION = "finance"
CREATOR_READ = {
    "policies": [
        {
            "name": "creator_list",
            "actions": ["list"],
            "when": {"eq": [{"file": "created_by"}, {"user": "user_id"}]},
        }
    ]
}


@pytest.fixture
def statements(db_session):
    seen: list[str] = []
    engine = db_session.bind.sync_engine

    def before(_conn, _cursor, statement, *_args):
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", before)
    yield seen
    event.remove(engine, "before_cursor_execute", before)


async def _seed(db_session, *, in_solution: bool, file_count: int):
    """A creator-only list policy, and files alternately owned by the caller.

    Each path also carries metadata in the other tier (org vs solution) that
    names the caller as creator for the files they do NOT own there, so a
    lookup in the wrong tier inverts the decision.
    """
    org = Organization(id=uuid4(), name=f"List-{uuid4().hex[:8]}", created_by="test")
    solution = Solution(
        id=uuid4(), slug=f"list-{uuid4().hex[:8]}", name="List", organization_id=org.id,
    )
    db_session.add_all([org, solution])
    await db_session.flush()
    solution_id = solution.id if in_solution else None
    db_session.add(FilePolicy(
        organization_id=org.id, solution_id=solution_id, location=LOCATION, path="",
        policies=CREATOR_READ, created_by=uuid4(),
    ))
    caller_id, other_id = str(uuid4()), str(uuid4())
    service = FilePolicyService(db_session)
    paths = [f"reports/{index}.csv" for index in range(file_count)]
    for index, path in enumerate(paths):
        owned = index % 2 == 0
        for tier_solution_id in (solution.id, None):
            in_listed_tier = tier_solution_id == solution_id
            await service.upsert_metadata(
                organization_id=org.id, solution_id=tier_solution_id,
                location=LOCATION, path=path, s3_key=f"{LOCATION}/{path}",
                created_by=caller_id if owned == in_listed_tier else other_id,
            )
    await db_session.flush()
    caller = SimpleNamespace(
        db=db_session,
        user=SimpleNamespace(
            user_id=caller_id, email="u@example.com", organization_id=str(org.id),
            is_platform_admin=False, role_ids=[], role_names=[], claims={},
        ),
    )
    return caller, org, solution_id, paths


async def _filter(caller, org, solution_id, paths):
    return await filter_listed_paths(
        caller, paths=paths, location=LOCATION, scope=str(org.id),
        solution_id=solution_id, organization_id=org.id,
    )


@pytest.mark.parametrize("in_solution", [False, True])
async def test_listing_query_count_does_not_grow_with_file_count(
    db_session, statements, in_solution: bool,
) -> None:
    costs = []
    for file_count in (4, 40):
        caller, org, solution_id, paths = await _seed(
            db_session, in_solution=in_solution, file_count=file_count,
        )
        statements.clear()
        allowed = await _filter(caller, org, solution_id, paths)
        costs.append(len(statements))
        assert allowed == paths[::2]

    assert costs[0] == costs[1]


@pytest.mark.parametrize("in_solution", [False, True])
async def test_listing_matches_per_path_authorization(db_session, in_solution: bool) -> None:
    from shared.file_access import authorize_file_policy

    caller, org, solution_id, paths = await _seed(
        db_session, in_solution=in_solution, file_count=6,
    )
    unlisted = "reports/no-metadata.csv"
    paths.append(unlisted)

    per_path = [
        path for path in paths
        if await authorize_file_policy(
            caller, action="list", location=LOCATION, scope=str(org.id), path=path,
            solution_id=solution_id, organization_id=org.id,
        )
    ]

    assert await _filter(caller, org, solution_id, paths) == per_path == paths[:-1:2]
