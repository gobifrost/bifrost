# Static worker handoff in a Compose rollout

A remote-owned static worker in the `draining` state has a pending or accepted drain. Its
`drain_acknowledged_at` timestamp records when its executor closed shared
admission and settled the claim already inside that gate. The gate covers
workflow and agent executions, summaries and backfills, local platform jobs,
and supervised services. The timestamp survives retirement. Until an executor
writes the receipt, the timestamp is null.

## Blue/green wait point

1. Apply the forward schema migration and qualify the replacement image and
   capacity. Every API replica eligible to own the retiring launcher must
   understand the handoff. Determine the retiring static worker incarnation IDs
   from their launcher-to-inventory mapping.
2. At the worker handoff step, request a drain for those old incarnations while
   their launchers and API control connections are still up. Poll the
   platform-admin `GET /api/platform/workers/instances?form=static` endpoint by
   exact incarnation ID, following `next_cursor` when needed. Wait for a
   non-null `drain_acknowledged_at` on each matching `draining` or `retired`
   row **before admitting the replacement and before stopping the old color**.
   Treat a lost worker, a missing receipt, or a changed incarnation as a
   reconciliation case. A compatible operator should use a bounded wait.
3. Admit distinct replacement workers and verify they are ready to take queued
   work. Keep the old launcher and its API owner connected until active runs
   report results and the old worker reaches `retired`. Then stop the old color.
   Supervised services are handed back through their existing leases.

The worker recognizes the existing canonical transition to `draining`.
An operator-facing internal request for that transition is a follow-up. It
should compare the exact launcher, incarnation, and current owner generation
under the existing lease, make repeat requests for the same drain idempotent,
and prevent an old color restart from silently admitting a new incarnation.
The request needs to leave the control connection and child processes alive
until retirement.

## Shutdown deadline

A Compose stop may complete the sequence for sufficiently short runs if claim
settlement, acknowledgement, run completion, and terminal result delivery all
fit inside the shutdown window. Production Compose gives the API and worker
services [310 seconds before forced stop](../../docker-compose.yml#L306).
The worker container runs a physical launcher. On SIGTERM it sends a
[`draining` event](../../api/src/worker/remote/launcher.py#L827), and the
[API owner starts a terminating drain](../../api/src/worker/remote/host.py#L844).
The [launcher waits up to 300 seconds](../../api/src/worker/remote/launcher.py#L835)
for its local children, jobs and pending terminal results. It can leave earlier
when those sets are empty, even if the API is still settling a claim.

The launcher then [shuts down](../../api/src/worker/remote/launcher.py#L119)
and [kills remaining children](../../api/src/worker/remote/launcher.py#L819).
The API owner also has a
[300-second drain grace](../../api/src/worker/remote/protocol.py#L58), starting
[after claim settlement and service handover](../../api/src/worker/pool_main.py#L932).
It [cancels outstanding consumers and drains workflow children with the remaining time](../../api/src/worker/pool_main.py#L937).
The launcher's earlier deadline can cut off a workflow or its terminal result
before the API owner's grace ends. Acknowledgement proves claim admission is
closed. Retirement proves the old executor has ended its drain. A planned
request must initiate the drain before Compose sends SIGTERM so that existing
work can finish within its own run timeout.
