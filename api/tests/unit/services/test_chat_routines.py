"""Local time scheduling and owner-only authorization."""

from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from src.core.principal import UserPrincipal
from src.models.contracts.chat_routines import RoutineDefinition
from src.services.chat_routines import _owner, next_occurrence


@pytest.mark.parametrize(
    ("cadence", "at", "after", "expected"),
    [
        ("hourly", "00:15", "2026-03-08T06:15Z", "2026-03-08T07:15Z"),
        ("hourly", "00:49", "2026-07-11T07:15Z", "2026-07-11T07:49Z"),
        ("hourly", "00:30", "2026-11-01T05:30Z", "2026-11-01T07:30Z"),
        ("weekdays", "08:00", "2026-03-06T13:00Z", "2026-03-09T12:00Z"),
        ("daily", "02:30", "2026-03-07T07:30Z", "2026-03-09T06:30Z"),
        ("daily", "01:30", "2026-11-01T05:30Z", "2026-11-02T06:30Z"),
        ("sunday", "02:30", "2026-03-01T07:30Z", "2026-03-15T06:30Z"),
    ],
)
def test_schedules_once_per_local_wall_time(cadence, at, after, expected):
    schedule = RoutineDefinition(
        name="Review",
        instructions="Summarize",
        cadence=cadence,
        local_time=at,
        timezone="America/New_York",
    )
    assert next_occurrence(
        schedule, datetime.fromisoformat(after)
    ) == datetime.fromisoformat(expected)


@pytest.mark.parametrize(
    "override",
    [
        {"owner_id": str(uuid4())},
        {"conversation_id": str(uuid4())},
        {"cadence": "* * * * *"},
        {"cadence": "once"},
        {"cadence": "hourly", "local_time": "08:40"},
        {"run_date": "2027-01-01"},
        {"timezone": "invalid"},
        {"local_time": "24:00"},
        {"instructions": "   "},
    ],
)
def test_scheduling_requires_valid_owner_independent_input(override):
    data = dict(
        name="Review",
        instructions="Summarize",
        cadence="daily",
        local_time="08:00",
        timezone="UTC",
    )
    with pytest.raises(ValidationError):
        RoutineDefinition.model_validate({**data, **override})


@pytest.mark.parametrize(
    "attr", ["impersonated_by_user_id", "workload_credential_id", "engine_execution_id"]
)
def test_indirect_callers_cannot_schedule(attr):
    user, org = uuid4(), uuid4()
    principal = UserPrincipal(
        user_id=user, email="test@example.com", organization_id=org
    )
    setattr(principal, attr, uuid4())
    with pytest.raises(HTTPException) as caught:
        _owner(
            SimpleNamespace(
                principal=principal,
                ctx=SimpleNamespace(user_id=user, home_organization_id=org),
            )
        )
    assert caught.value.status_code == 403


@pytest.mark.parametrize("missing", ["chat.execute", "chat.schedule", "ai.execute"])
async def test_every_personal_grant_is_required_at_home(missing, monkeypatch):
    from src.services import chat_routines

    home = uuid4()
    caller = SimpleNamespace(ctx=SimpleNamespace(home_organization_id=home))
    monkeypatch.setattr(
        chat_routines,
        "allows_permission",
        lambda who, permission, target: (
            who is caller and permission != missing and target == home
        ),
    )
    assert not await chat_routines.scheduling_allowed(None, caller, home)
    assert not await chat_routines.scheduling_allowed(None, caller, uuid4())


def test_one_time_wall_clock_rejects_missing_hour_and_selects_first_fold():
    data = dict(
        name="Review",
        instructions="Ask me",
        timezone="America/New_York",
        cadence="once",
    )
    now = datetime.fromisoformat("2026-01-01T00:00Z")
    missing = RoutineDefinition.model_validate(
        {**data, "local_time": "02:30", "run_date": "2026-03-08"}
    )
    with pytest.raises(HTTPException, match="future date"):
        next_occurrence(missing, now)
    repeated = RoutineDefinition.model_validate(
        {**data, "local_time": "01:30", "run_date": "2026-11-01"}
    )
    assert next_occurrence(repeated, now) == datetime.fromisoformat("2026-11-01T05:30Z")


@pytest.mark.parametrize(
    "change", ["actor", "agent", "impersonation", "origin", "org", "cancelled"]
)
async def test_matching_owner_alone_cannot_authorize_an_unattended_tool(change):
    from unittest.mock import AsyncMock

    from src.services.chat_routines import authorize_scheduled_tool

    owner, agent, org = uuid4(), uuid4(), uuid4()
    runtime = SimpleNamespace(
        kind="agent_run",
        credential_id=uuid4(),
        run_user=SimpleNamespace(user_id=owner),
        acting_user_id=owner,
        workflow_id=None,
        organization_id=org,
        impersonated_by_user_id=None,
        impersonation_session_id=None,
    )
    caller = SimpleNamespace(
        principal=SimpleNamespace(runtime_authority=runtime, user_id=owner)
    )
    run = SimpleNamespace(
        status="running",
        trigger_type="chat",
        trigger_source="chat.routine",
        agent_id=agent,
        run_user_id=owner,
        acting_user_id=owner,
        org_id=org,
    )
    if change == "actor":
        runtime.acting_user_id = uuid4()
    elif change == "agent":
        run.agent_id = uuid4()
    elif change == "impersonation":
        runtime.impersonation_session_id = uuid4()
    elif change == "origin":
        run.trigger_source = "webhook"
    elif change == "org":
        run.org_id = uuid4()
    else:
        run.status = "cancelled"
    db = AsyncMock()
    db.get.return_value = run
    with pytest.raises(ValueError, match="requires"):
        await authorize_scheduled_tool(db, caller, agent)


def test_schedule_tool_cannot_supply_identity_or_change_the_agent():
    from src.models.contracts.chat_routines import RoutineRequest
    from src.services.chat_routines import routine_tool

    tool = routine_tool("Asia/Kathmandu")
    assert "Asia/Kathmandu" in tool.description
    assert set(tool.parameters["properties"]) == {
        "instructions",
        "name",
        "run_date",
        "cadence",
        "local_time",
    }
    with pytest.raises(ValidationError, match="agent_id"):
        RoutineRequest.model_validate(
            dict(
                name="Review",
                instructions="Ask",
                cadence="weekdays",
                local_time="08:00",
                agent_id=str(uuid4()),
            )
        )
