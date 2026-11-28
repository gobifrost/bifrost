"""Private PostgreSQL prototype for one durable agent attempt.

Uses the existing run, dispatch and worker tables. The experimental tables
are confined to the disposable test database. No API route selects this path.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from typing import Any
from uuid import uuid4

import pytest
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RequestUsage
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from shared.agent_model_compute import deserialize_model_response, serialize_model_request, serve_model_request

from src.models.orm.agent_runs import AgentRun
from src.models.orm.execution_workers import ExecutionWorker
from src.services.execution.agent_run_dispatch import stage_agent_run

OWNER = """
owner AS MATERIALIZED (
    SELECT id, remote_owner_lease_expires_at FROM execution_workers
    WHERE id = :worker AND remote_owner_id = :owner
      AND remote_launcher_id = :launcher AND remote_session_generation = :generation
      AND state = 'ready'
    FOR UPDATE
), current_owner AS MATERIALIZED (
    SELECT id, remote_owner_lease_expires_at FROM owner
    WHERE remote_owner_lease_expires_at > clock_timestamp()
)
"""
CLAIM = text(f"""
WITH {OWNER},
locked_run AS MATERIALIZED (
    SELECT r.id FROM agent_runs r JOIN current_owner ON true
    WHERE r.id = :run AND r.status = 'queued'
    FOR UPDATE OF r SKIP LOCKED
), locked_dispatch AS MATERIALIZED (
    SELECT d.id, d.subject_id, to_jsonb(d) AS snapshot FROM work_dispatches d
    JOIN locked_run r ON r.id = d.subject_id
    WHERE d.family = 'agent_run' AND d.handler = 'agent.run' AND d.handler_version = 1
      AND d.assigned_worker_id IS NULL
    FOR UPDATE OF d SKIP LOCKED
), started AS (
    UPDATE agent_runs r SET status = 'running', started_at = clock_timestamp()
    FROM locked_dispatch d WHERE r.id = d.subject_id RETURNING r.id
), attempt AS (
    INSERT INTO agent_attempt_probe (
        id, run_id, worker_id, generation, owner_generation, envelope_digest, dispatch_snapshot, claim_id
    )
    SELECT :attempt, started.id, current_owner.id,
        1 + COALESCE((SELECT max(generation) FROM agent_attempt_probe WHERE run_id = started.id), 0),
        :generation, :digest, locked_dispatch.snapshot, :attempt
    FROM started, current_owner, locked_dispatch
    RETURNING id, run_id, worker_id
), claim AS (
    INSERT INTO execution_worker_claims (id, worker_id, family, subject_id)
    SELECT id, worker_id, 'agent_run', run_id FROM attempt RETURNING id
), consumed AS (
    DELETE FROM work_dispatches d USING started, claim
    WHERE d.id = (SELECT id FROM locked_dispatch)
    RETURNING d.payload
)
SELECT attempt.id, attempt.run_id, consumed.payload FROM attempt, consumed
""")

ATTEMPT = """
locked_run AS MATERIALIZED (
    SELECT r.id, a.claim_id FROM agent_runs r JOIN current_owner ON true
    JOIN agent_attempt_probe a ON a.run_id = r.id
    WHERE r.id = :run AND r.status = 'running'
      AND a.id = :attempt AND a.generation = :attempt_generation
      AND a.owner_generation = :generation AND a.worker_id = current_owner.id AND a.active
    FOR UPDATE OF r
), current_attempt AS MATERIALIZED (
    SELECT locked_run.id, locked_run.claim_id FROM locked_run, current_owner
    WHERE current_owner.remote_owner_lease_expires_at > clock_timestamp()
)
"""

# The permit updates the same attempt row. An absence check on the effect
# table could read a snapshot taken before a concurrent permit committed.
RELEASE_UNSTARTED = text(f"""
WITH {OWNER}, {ATTEMPT},
locked_claim AS MATERIALIZED (
    SELECT c.id FROM execution_worker_claims c, current_attempt, current_owner
    WHERE c.id = current_attempt.claim_id AND c.subject_id = current_attempt.id
      AND c.worker_id = current_owner.id AND c.family = 'agent_run'
    FOR UPDATE OF c
),
retired AS (
    UPDATE agent_attempt_probe a SET active = false
    FROM current_attempt, current_owner, locked_claim
    WHERE a.id = :attempt AND a.run_id = current_attempt.id
      AND a.active AND NOT a.effect_admitted
      AND current_owner.remote_owner_lease_expires_at > clock_timestamp()
    RETURNING a.run_id, a.dispatch_snapshot
), released AS (
    DELETE FROM execution_worker_claims c USING retired, locked_claim
    WHERE c.id = locked_claim.id AND c.subject_id = retired.run_id
    RETURNING c.subject_id
), requeued AS (
    UPDATE agent_runs r SET status = 'queued', started_at = NULL
    FROM released WHERE r.id = released.subject_id RETURNING r.id
)
INSERT INTO work_dispatches
SELECT snapshot.* FROM retired JOIN requeued ON requeued.id = retired.run_id
CROSS JOIN LATERAL jsonb_populate_record(NULL::work_dispatches, retired.dispatch_snapshot) snapshot
RETURNING id
""")

# A duplicate cannot acquire a new permit even with the same request bytes.
# The gateway must read the retained receipt and reconcile an uncertain outcome.
PERMIT = text(f"""
WITH {OWNER}, {ATTEMPT},
current_epoch AS MATERIALIZED (
    SELECT v.version FROM authz_versions v, current_attempt
    WHERE v.subject_kind = 'global'
      AND v.subject_id = '00000000-0000-0000-0000-000000000000'
      AND v.version = :epoch
    FOR SHARE OF v
), admitted AS (
    INSERT INTO agent_operation_probe (run_id, attempt_id, operation_id, request_digest)
    SELECT current_attempt.id, :attempt, :operation, :request_digest
    FROM current_attempt, current_epoch, current_owner
    WHERE current_owner.remote_owner_lease_expires_at > clock_timestamp()
    ON CONFLICT (run_id, operation_id) DO NOTHING
    RETURNING attempt_id, operation_id
)
UPDATE agent_attempt_probe a SET effect_admitted = true
FROM admitted WHERE a.id = admitted.attempt_id
RETURNING admitted.operation_id
""")

RELEASE_OUTCOME = text(f"""
WITH {OWNER}, {ATTEMPT},
current_epoch AS MATERIALIZED (
    SELECT v.version FROM authz_versions v, current_attempt
    WHERE v.subject_kind = 'global'
      AND v.subject_id = '00000000-0000-0000-0000-000000000000'
      AND v.version = :epoch FOR SHARE OF v
)
SELECT o.response FROM agent_operation_probe o, current_attempt, current_epoch, current_owner
WHERE o.run_id = current_attempt.id AND o.operation_id = :operation
  AND o.request_digest = :request_digest AND o.response IS NOT NULL
  AND current_owner.remote_owner_lease_expires_at > clock_timestamp()
""")

TAKE_OVER = text(f"""
WITH {OWNER},
locked_run AS MATERIALIZED (
    SELECT r.id FROM agent_runs r JOIN current_owner ON true
    WHERE r.id = :run AND r.status = 'running'
      AND EXISTS (
          SELECT 1 FROM execution_worker_claims c
          WHERE c.family = 'agent_run' AND c.subject_id = r.id
            AND c.worker_id = current_owner.id
      )
    FOR UPDATE OF r
), retired AS (
    UPDATE agent_attempt_probe a SET active = false
    FROM locked_run, current_owner
    WHERE a.run_id = locked_run.id AND a.active AND a.worker_id = current_owner.id
      AND a.owner_generation < :generation
      AND current_owner.remote_owner_lease_expires_at > clock_timestamp()
    RETURNING a.run_id, a.worker_id, a.generation, a.envelope_digest, a.dispatch_snapshot,
        a.effect_admitted, a.claim_id
)
INSERT INTO agent_attempt_probe (
    id, run_id, worker_id, generation, owner_generation, envelope_digest, dispatch_snapshot,
    effect_admitted, claim_id
)
SELECT :attempt, run_id, worker_id, generation + 1, :generation, envelope_digest,
    dispatch_snapshot, effect_admitted, claim_id
FROM retired
RETURNING id
""")

# Evidence written by the API that made the provider call is independent of
# the worker's authority to advance the run.
RECORD_MODEL_OUTCOME = text("""
WITH recorded AS (
    UPDATE agent_operation_probe SET response = :response
    WHERE run_id = :run AND attempt_id = :attempt AND operation_id = :operation
      AND request_digest = :request_digest AND response IS NULL
    RETURNING run_id, operation_id
)
INSERT INTO ai_usage (agent_run_id, receipt_id, provider, model, input_tokens, output_tokens)
SELECT run_id, operation_id, 'fixture', 'single-turn', :input_tokens, :output_tokens FROM recorded
RETURNING receipt_id
""")

FINISH = text(f"""
WITH {OWNER}, {ATTEMPT},
finished AS (
    UPDATE agent_runs r SET status = 'completed', completed_at = clock_timestamp()
    FROM current_attempt WHERE r.id = current_attempt.id
      AND EXISTS (
        SELECT 1 FROM agent_operation_probe o
        JOIN ai_usage u ON u.agent_run_id = o.run_id AND u.receipt_id = o.operation_id
        WHERE o.run_id = r.id AND o.operation_id = :operation AND o.response IS NOT NULL
      )
      AND NOT EXISTS (
        SELECT 1 FROM agent_operation_probe o WHERE o.run_id = r.id AND o.response IS NULL
      )
    RETURNING r.id
)
UPDATE agent_attempt_probe a SET active = false FROM finished
WHERE a.run_id = finished.id AND a.id = :attempt
RETURNING a.id
""")


@pytest.fixture
async def prototype(async_session_factory):
    run_id = uuid4()
    worker_keys = []
    async with async_session_factory() as db:
        await db.execute(text("""
            CREATE TABLE agent_attempt_probe (
                id uuid PRIMARY KEY, run_id uuid NOT NULL REFERENCES agent_runs(id),
                worker_id uuid NOT NULL, generation integer NOT NULL,
                owner_generation bigint NOT NULL,
                envelope_digest text NOT NULL, dispatch_snapshot jsonb NOT NULL,
                active boolean NOT NULL DEFAULT true,
                effect_admitted boolean NOT NULL DEFAULT false,
                claim_id uuid NOT NULL,
                UNIQUE (run_id, generation)
            )
        """))
        await db.execute(text("""
            CREATE UNIQUE INDEX agent_attempt_probe_active ON agent_attempt_probe (run_id) WHERE active
        """))
        await db.execute(text("""
            CREATE TABLE agent_operation_probe (
                run_id uuid NOT NULL REFERENCES agent_runs(id),
                attempt_id uuid NOT NULL REFERENCES agent_attempt_probe(id),
                operation_id uuid NOT NULL, request_digest text NOT NULL, response bytea,
                PRIMARY KEY (run_id, operation_id)
            )
        """))
        db.add(AgentRun(id=run_id, trigger_type="manual", status="queued"))
        await db.flush()
        stage_agent_run(db, run_id=run_id, context={"fixture": True}, message={"run_id": str(run_id)})
        epoch = await db.scalar(text("SELECT version FROM authz_versions WHERE subject_kind = 'global'"))
        assert epoch is not None
        for _ in range(2):
            worker, owner, launcher, attempt = (uuid4() for _ in range(4))
            db.add(ExecutionWorker(
                id=worker, form="static", state="ready", remote_owner_id=owner,
                remote_launcher_id=launcher, remote_session_generation=1,
                remote_owner_lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=2),
            ))
            worker_keys.append({
                "worker": worker, "owner": owner, "launcher": launcher, "generation": 1,
                "run": run_id, "attempt": attempt, "attempt_generation": 1,
                "digest": "fixture-envelope", "operation": uuid4(), "request_digest": "fixture-request",
                "epoch": epoch,
            })
        await db.commit()

    async def execute(statement, keys: dict[str, Any]):
        async with async_session_factory() as db:
            result = await db.execute(statement, keys)
            row = result.one_or_none() if result.returns_rows else None
            await db.commit()
            return row

    try:
        yield execute, worker_keys, run_id
    finally:
        async with async_session_factory() as db:
            await db.execute(text("DROP TABLE agent_operation_probe"))
            await db.execute(text("DROP TABLE agent_attempt_probe"))
            await db.execute(text("DELETE FROM execution_worker_claims WHERE subject_id = :run"), {"run": run_id})
            await db.execute(text("DELETE FROM work_dispatches WHERE subject_id = :run"), {"run": run_id})
            await db.execute(text("DELETE FROM ai_usage WHERE agent_run_id = :run"), {"run": run_id})
            await db.execute(text("DELETE FROM agent_runs WHERE id = :run"), {"run": run_id})
            for keys in worker_keys:
                await db.execute(text("DELETE FROM execution_workers WHERE id = :worker"), keys)
            await db.commit()


async def test_concurrent_claims_produce_one_attempt_and_one_envelope(prototype) -> None:
    execute, workers, _ = prototype
    claims = await asyncio.gather(*(execute(CLAIM, keys) for keys in workers))
    [claimed] = [row for row in claims if row is not None]
    assert claimed.payload == {"fixture": True}
    winner = next(keys for keys in workers if keys["attempt"] == claimed.id)
    assert await execute(CLAIM, winner) is None


async def test_unstarted_release_restores_dispatch_without_replaying_admitted_operation(prototype) -> None:
    execute, (first, second), _ = prototype
    inspect_dispatch = text("SELECT to_jsonb(d) AS snapshot FROM work_dispatches d WHERE subject_id = :run")
    original = await execute(inspect_dispatch, first)
    assert original is not None
    assert await execute(CLAIM, first) is not None
    assert await execute(RELEASE_UNSTARTED, first) is not None
    assert await execute(inspect_dispatch, first) == original
    assert await execute(PERMIT, first) is None

    replacement = {**second, "attempt_generation": 2}
    assert await execute(CLAIM, replacement) is not None
    assert await execute(PERMIT, replacement) is not None
    assert await execute(RELEASE_UNSTARTED, replacement) is None
    assert await execute(inspect_dispatch, replacement) is None


async def test_release_waiting_on_model_admission_cannot_requeue(prototype, async_session_factory) -> None:
    execute, (worker, _), run_id = prototype
    assert await execute(CLAIM, worker) is not None

    async with (
        async_session_factory() as admitting,
        async_session_factory() as releasing,
        async_session_factory() as observer,
    ):
        blocker = await admitting.scalar(text("SELECT pg_backend_pid()"))
        waiter = await releasing.scalar(text("SELECT pg_backend_pid()"))
        assert (await admitting.execute(PERMIT, worker)).one_or_none() is not None
        release = asyncio.create_task(releasing.execute(RELEASE_UNSTARTED, worker))
        try:
            async with asyncio.timeout(5):
                while not await observer.scalar(text("""
                    SELECT CAST(:blocker AS integer) = ANY(pg_blocking_pids(CAST(:waiter AS integer)))
                """), {"blocker": blocker, "waiter": waiter}):
                    assert not release.done(), "Release did not wait for the model admission"
                await admitting.commit()
                assert (await release).one_or_none() is None
                await releasing.commit()
        finally:
            if not release.done():
                release.cancel()
            await asyncio.gather(release, return_exceptions=True)

    status = await execute(text("SELECT status FROM agent_runs WHERE id = :run"), {"run": run_id})
    assert status is not None and status.status == "running"


async def test_cancel_fences_new_operations_and_duplicate_permits(prototype) -> None:
    execute, (worker, _), run_id = prototype
    assert await execute(CLAIM, worker) is not None
    assert await execute(PERMIT, worker) is not None
    assert await execute(PERMIT, worker) is None
    await execute(text("UPDATE agent_runs SET status = 'cancelling' WHERE id = :run"), {"run": run_id})
    assert await execute(PERMIT, {**worker, "operation": uuid4()}) is None
    assert await execute(FINISH, worker) is None


async def test_superseded_worker_cannot_admit_or_finish(prototype) -> None:
    execute, (worker, _), _ = prototype
    assert await execute(CLAIM, worker) is not None
    await execute(text("""
        UPDATE execution_workers SET remote_session_generation = 2 WHERE id = :worker
    """), worker)
    assert await execute(PERMIT, worker) is None
    assert await execute(FINISH, worker) is None

    replacement = {**worker, "generation": 2}
    assert await execute(PERMIT, replacement) is None
    assert await execute(FINISH, replacement) is None


async def test_current_attempt_finishes_once(prototype) -> None:
    execute, (worker, _), _ = prototype
    assert await execute(CLAIM, worker) is not None
    assert await execute(FINISH, worker) is None
    assert await execute(PERMIT, worker) is not None
    assert await execute(FINISH, worker) is None
    assert await execute(RECORD_MODEL_OUTCOME, {
        **worker, "response": b"result", "input_tokens": 3, "output_tokens": 2,
    }) is not None
    assert await execute(FINISH, {**worker, "operation": uuid4()}) is None
    assert await execute(FINISH, worker) is not None
    assert await execute(FINISH, worker) is None
    assert await execute(PERMIT, worker) is None


async def test_stale_authority_epoch_cannot_obtain_model_permit(prototype) -> None:
    execute, (worker, _), _ = prototype
    assert await execute(CLAIM, worker) is not None
    await execute(text("SELECT authz_epoch_bump_once()"), {})
    assert await execute(PERMIT, worker) is None


async def test_concurrent_model_admission_reserves_one_provider_call(prototype) -> None:
    execute, (worker, _), _ = prototype
    assert await execute(CLAIM, worker) is not None
    permits = await asyncio.gather(*(execute(PERMIT, worker) for _ in range(2)))
    assert sum(permit is not None for permit in permits) == 1


async def test_usage_conflict_rolls_back_the_outcome(prototype) -> None:
    execute, (worker, _), run_id = prototype
    assert await execute(CLAIM, worker) is not None
    assert await execute(PERMIT, worker) is not None
    await execute(text("""
        INSERT INTO ai_usage (agent_run_id, receipt_id, provider, model, input_tokens, output_tokens)
        VALUES (:run, :operation, 'fixture', 'conflicting-outcome', 1, 1)
    """), worker)

    with pytest.raises(IntegrityError):
        await execute(RECORD_MODEL_OUTCOME, {
            **worker, "response": b"result", "input_tokens": 3, "output_tokens": 2,
        })

    assert await execute(RELEASE_OUTCOME, worker) is None
    assert await execute(FINISH, worker) is None
    accounted = await execute(text("""
        SELECT count(*) AS records, sum(input_tokens + output_tokens) AS tokens
        FROM ai_usage WHERE agent_run_id = :run
    """), {"run": run_id})
    assert accounted is not None
    assert (accounted.records, accounted.tokens) == (1, 2)


async def test_model_receipt_records_known_usage_after_owner_loss(prototype) -> None:
    execute, (worker, _), run_id = prototype
    assert await execute(CLAIM, worker) is not None
    request = serialize_model_request(
        [ModelRequest(parts=[UserPromptPart("go")])], ModelRequestParameters()
    )
    operation = {**worker, "request_digest": sha256(request).hexdigest()}
    assert await execute(PERMIT, operation) is not None
    assert await execute(FINISH, worker) is None, "a prepared effect needs an outcome"

    model = FunctionModel(lambda _messages, _info: ModelResponse(
        parts=[TextPart("done")],
        usage=RequestUsage(input_tokens=3, output_tokens=2),
    ))
    response = await serve_model_request(model, None, request)
    usage = deserialize_model_response(response).usage
    await execute(text("""
        UPDATE execution_workers SET remote_session_generation = 2 WHERE id = :worker
    """), worker)
    outcome = {
        **operation, "response": response,
        "input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens,
    }
    assert await execute(RECORD_MODEL_OUTCOME, outcome) is not None
    assert await execute(RECORD_MODEL_OUTCOME, outcome) is None
    assert await execute(FINISH, worker) is None
    assert await execute(RELEASE_OUTCOME, operation) is None
    replacement = {
        **operation, "generation": 2, "attempt_generation": 2, "attempt": uuid4(),
    }
    assert await execute(TAKE_OVER, replacement) is not None
    assert await execute(TAKE_OVER, replacement) is None
    assert await execute(PERMIT, replacement) is None
    assert await execute(RELEASE_OUTCOME, {**replacement, "request_digest": "other"}) is None
    recovered = await execute(RELEASE_OUTCOME, replacement)
    assert recovered is not None
    assert deserialize_model_response(recovered.response).text == "done"
    await execute(text("SELECT authz_epoch_bump_once()"), {})
    assert await execute(RELEASE_OUTCOME, replacement) is None
    accounted = await execute(text("""
        SELECT count(*) AS records, sum(input_tokens + output_tokens) AS tokens
        FROM ai_usage WHERE agent_run_id = :run
    """), {"run": run_id})
    assert accounted is not None
    assert (accounted.records, accounted.tokens) == (1, 5)
