# Static worker handoff in a Compose rollout

A remote-owned static worker in the `draining` state has a pending or accepted drain. Its
`drain_acknowledged_at` timestamp records when its executor closed shared
admission and settled the claim already inside that gate. The gate covers
workflow and agent executions, summaries and backfills, local platform jobs,
and supervised services. The timestamp survives retirement. Until an executor
writes the receipt, the timestamp is null.

## Blue/green handoff

Use an updated CLI with global `platform.read` to list workers and
`platform.readwrite` to request a drain. Upgrade all API replicas first.
Keep the old launchers connected to a compatible API and the same database
throughout the upgrade.

1. Run `bifrost workers list --form static --json`. Match the live hostname to
   the old Compose container and save its exact instance UUID. A restart creates
   a new UUID. Do not select a worker by version alone.
2. For compatible versions, bring up the replacement workers first and confirm
   they are ready. Keep restart automation from recreating retiring containers.
3. For each old instance, run the following, allowing as much time as the work
   needs. A timeout ends the CLI wait and leaves the drain in effect.

   ```sh
   bifrost workers drain "$old_worker_id" --wait --timeout 7200 --json
   ```

4. Only remove the old containers after all selected workers have retired and
   no new instance has appeared for an old container. A missing, lost or
   unexpectedly restarted worker needs investigation. Do not tear down shared
   dependencies.

The CLI calls `POST /api/platform/workers/{worker_id}/drain` with no body.
The request takes effect only for a normal-lane static launcher with a current
owner. Repeating the same planned request is safe, including after retirement.
Kubernetes Jobs and externally managed capacity use their own controllers.

If old and new workers cannot accept jobs concurrently, omit `--wait` and poll
`GET /api/platform/workers/instances?form=static&worker_id=<uuid>` for a
non-null `drain_acknowledged_at` on each draining or retired instance before
admitting the replacements. Work may queue during this interval. Then use
`--wait` to verify retirement before stopping any old container.

## Shutdown deadline

The default physical stop grace is 300 seconds. For a longer grace set
`BIFROST_WORKER_DRAIN_GRACE_SECONDS` on the API and workers and raise
`BIFROST_WORKER_STOP_GRACE_PERIOD` for Compose too. For example, use
`900` and `910s`, respectively. The CLI wait timeout is independent.

On SIGTERM the [physical launcher](../../api/src/worker/remote/launcher.py)
asks the [API owner](../../api/src/worker/remote/host.py) to stop taking work.
The launcher waits for its local children, jobs and pending results until its
deadline. It can exit earlier if they are empty, even while the API is still
settling a claim. When its deadline expires it kills remaining children.

The [API executor](../../api/src/worker/pool_main.py) starts its own grace
after claim settlement and service handover. The launcher can reach its
deadline first. Acknowledgement proves admission is closed, while retirement
proves the old executor has ended its drain. For long runs, request the
planned drain and wait for retirement before sending SIGTERM.
