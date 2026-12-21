# Instance Drain for Planned Full Stops

[Issue #1764](https://github.com/gobifrost/bifrost/issues/1764) describes a Compose upgrade where long runs and outstanding MCP requests exhausted both shutdown budgets. The [operator procedure](../../runbooks/static-worker-handoff.md#full-stop-upgrades) coordinates a full stop across API replicas and workers. Per-worker retirement continues to support rolling handoffs.

## Admission and Claims

The platform API commits a generation in PostgreSQL under an exclusive transaction advisory lock. Each synchronous intake and worker claim takes the shared lock before reading the state in a fresh statement. This orders acceptance and assignment against drain without serializing ordinary requests with one another. The generation survives restarts. Resume must name it, which prevents an old deployment script from undoing a later drain.

A sync dispatch committed before drain remains claimable. The [claim transaction](../../../api/src/services/worker_pool/claims.py) uses the same eligibility predicate for selection and head-of-line blocking. Held async work therefore cannot prevent a previously accepted synchronous request from completing. Already admitted requests and live parents can still issue the sync work they depend on. Ordinary async work stays in the durable queue. Resume gives held work a fresh capacity window and preserves its queue order.

Platform jobs finish under their existing leases. Supervisors receive cooperative stop requests and retain service desired state. The scheduler continues recording events while available and uses its existing occurrence keys and bounded catch-up across downtime.

## MCP and Readiness

The [MCP router](../../../api/src/routers/mcp.py) uses stateless Streamable HTTP with JSON replies. It rejects GET notification streams. The SDK manager belongs to app lifespan, so a full-stop drain acts on each request transport before the server begins its graceful shutdown wait.

Every API replica checks the generation when admitting MCP requests. The response tracker holds a request token through completion or disconnect. During drain, the replica heartbeat closes transports waiting for a request body or lingering after a final reply. A tool handling an accepted request keeps its transport through response delivery.

Each online API replica acknowledges the generation on its existing heartbeat once its tracked responses finish. Status combines those acknowledgements with live workflow, agent and summary states, assigned dispatches, pending sync dispatches, active platform jobs and service attempts in one query. Historical worker claims survive completed runs and cannot establish activity by themselves. Operators wait for the readiness flag before stopping the stack.
