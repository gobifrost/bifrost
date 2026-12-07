# Staged readiness for remote Normal workers

Draft for maintainer review. Tracks [#1594](https://github.com/gobifrost/bifrost/issues/1594).

## Motivation

While qualifying scale-to-zero capacity for an existing Bifrost installation, we measured how long the first workflow waits for a cold Normal worker. The launcher already warms Workflow and Agent templates in parallel. Initial inventory waits for both, so a workflow may wait for the Agent template after its own runtime is ready. [Launcher on `d331b5943`](../../../api/src/worker/remote/launcher.py)

On the historical `a7212c2fa` lab stack, the staged arm let workflows claim during Agent warmup. Over 30 matched starts, p95 time to first workflow code went from 6.81 s to 3.59 s and the median paired saving was 3.12 s. Both arms used the same cached lab image with a flag switched between them. The run includes native container launch and excludes hosted provisioning. Eight Agent-first pairs had 6.71 s median completion in both arms. Agent-template readiness p95 moved from 5.77 s to 6.05 s in that small cohort. Rerun on current main before setting expectations for either workload.

## Proposed prototype

Start with explicitly enabled static remote Normal workers on dedicated memory domains. Both templates still warm and the worker reaches its full Normal capability. Keep `supported_handlers` as the negotiated capability. Publish a separate set for handlers that can claim now, bound to the worker incarnation, owner fence, and package generation. The launcher and API negotiate support before using staged inventory. Old peers, uncertain state, and insufficient memory headroom use the existing full-ready barrier.

| Phase | Claims and placement | Memory and recovery |
| --- | --- | --- |
| Starting | Count the physical worker once as starting. Finish fenced inventory adoption and package replay before opening claims. | Verify the memory domain, initial baseline, and isolated Agent warmup budget. |
| Workflow-ready | The current owner may admit eligible workflows. Agent, summaries, services, and platform jobs wait. Expected Agent capacity expires at a bounded deadline. | Charge the warmup reserve until the Agent template reaches steady memory or is reaped. Keep existing memory pressure checks active. |
| Transition to fully ready | Close new claims briefly while admitted work and terminal results settle. Reconcile owner, routes, and package generation. | Sample the baseline at quiescence. Publish ready handlers and their recalibrated budget atomically. If the worker cannot reconcile by the deadline, drain. |
| Fully ready | Publish all supported Normal handlers through existing claim gates. | Calibrate against the measured memory and package generation. |
| Failed warmup or timed-out transition | Clear expected capacity immediately. Close new claims and drain existing routes through their normal terminal path. | Retain the reserve until reaping and sampling confirm memory is clear. Retire after bounded route and process cleanup. |

Placement needs the same ready set as claims. Filtering Agent claims only in the executor would still let the controller count a warming worker as available Agent capacity. Expected capacity can suppress duplicate provisioning for a bounded interval. It cannot satisfy an immediate claim. Persist or reconstruct that interval through the same ownership fence so an API takeover neither duplicates capacity nor extends the grace period. [Controller placement](../../../api/src/services/worker_pool/controller.py) · [Claim and registration logic](../../../api/src/services/worker_pool/claims.py)

### Invariants and fallback

- **Ownership.** Only the current fenced owner can admit a route or publish readiness. Reconnect and takeover reconcile the phase with launcher inventory. Permanent capability is insufficient evidence of readiness. Drain partially ready workers before rolling back support for staged inventory.
- **Package generation.** Complete [#1585](https://github.com/gobifrost/bifrost/pull/1585) replay before any claim. If recycle invalidates staged inventory, close claims and reconcile again. Publish the final budget only for the generation measured. Reuse the Agent template across a generation change only if its dependencies are demonstrably isolated from that change.
- **Memory.** Measured baseline, live admission holds, and warmup reserve fit within the certified memory domain limit. The historical patch held 768 MiB for the worker's lifetime and stopped measuring peak at first workflow completion. Measure peak through full readiness and enforce a limit that isolates warmup from admitted work. A p99 or observed maximum informs sizing but cannot enforce the limit. Keep the full barrier when isolation is unavailable. A later shared-host design must account at the physical cgroup level.
- **Durability.** Keep the existing terminal-result and acknowledgment path when Agent warmup fails. Let claimed workflows finish or reach the existing explicit drain outcome. Reap both templates on cancellation or shutdown. Budget expiry or Agent failure clears expected capacity immediately.
- **Liveness.** Bound the time spent closing admissions to get a quiescent sample. A continuously busy worker must either reach full readiness or drain once. Test that placement still prefers fully ready peers where appropriate and can recover demand after failed warmup.

## Qualification

Model the state transitions before implementing. Exercise delayed and failed init, memory exhaustion, owner loss and takeover, mixed old/new components, package replay and recycle during transition, sustained backlog, and cancellation. Assert the memory, ready-handler, ownership and terminal-result invariants at each step.

Run at least 30 matched pairs each for workflow-first and Agent-first, with the same current-main base, resource limits, and cache state. Alternate arms. Use a real SDK workflow with a checked durable result and an Agent with an offline model fixture. Add a mixed queue and a resource-contention cohort. Measure launch, requirements, template ready, claim, first code, and durable result. Report p50/p95, paired differences, all failures, peak memory through both template warmups, and throughput with concurrent warm work. Hosted qualification measures provisioning separately and has its own approval.

## Decisions for review

1. Is per-handler readiness the right placement contract for a static Normal prototype?
2. What Agent-first latency and warm-throughput bounds should the prototype meet?
3. Which memory isolation can enforce the warmup limit on the first supported host?

A later experiment could let the API provide a startup hint derived from the workload that triggered scale-out. The hint would prioritize warmup while the queue, authorization, and admission checks continue to govern claims. Managed Job reservations, external providers, and shared memory domains require separate qualification.
