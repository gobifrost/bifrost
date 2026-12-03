# Nested Roles Spike

A role inclusion is a saved instruction, such as “Lead includes Triage.”
Store that instruction once, using role IDs as foreign keys. Compute the
effective roles from direct assignments and inclusion links. An indexed
recursive query using `UNION` can deduplicate a role reached more than once
at the same boundary. A reverse index supports finding all roles that
include a changed role, directly or indirectly.

Use an empty edge table on upgrade. Keep the links between custom roles.
Serialize graph mutations and reject any update that creates a cycle.
Use the same transaction and a consistent locking order for checks that
protect assignments, configured defaults, and externally provisioned
users against concurrent changes to the graph or its permissions.

## What the Prototype Exercises

The test creates disposable Postgres tables with an organization-bound
role assignment and two paths to an included role. It feeds the effective
membership for each target into the real table and file policy engines.
It exercises SQL compilation for table reads, the WebSocket subscription
probe and message filter, and table mutations. It also runs the real file
policy service against a Global policy document shared by two organizations
and a Global file target, using the same request cache for the decisions.
It checks that a Global target needs its own Platform assignment. It also
exercises redundant and last-path removal, role rename, and role deletion
with cascading foreign keys.

The prototype models Organization and Platform boundaries. The production
resolver also needs Managed Organizations boundaries, base-role permissions,
and the direct role membership used by existing policies.

## Policy Semantics

- For named permissions, evaluate each inherited permission at the
  boundary of its originating assignment. A custom base role supplies
  inherited permissions at the home boundary.
- For existing `has_role` predicates, keep the direct-role facts they
  depend on and add only inherited memberships applicable at the policy
  target. Treat any change to the scoping of direct assignments as a
  separate compatibility decision. Resolve against the table's owning
  scope and, for files, the actual file scope or Solution install. An
  organization file may inherit its policy document from Global while
  retaining its organization as the subject of the check. A Global resource
  does not receive inherited membership from an organization assignment.
- Scope the policy principal before evaluation. The SQL compiler resolves
  `has_role` to a constant, while mutation and file paths evaluate the same
  function in Python. Policies can also reference `user.role_ids` and
  `user.role_names` directly. Give both forms the same target-specific
  membership. If the policy principal is memoized, include the target in
  the cache key.
- Boolean negation matters. A rule granting when `not(has_role(...))`
  can grant access after an inclusion is removed. Audit the before and
  after membership for graph edits and include negated predicates in
  policy impact and regression checks.
- Evaluate runtime policies for the existing run user. Preserve the
  explicit policy authority used by Full workflows and the ordinary
  reach checks that precede policy evaluation.

## Production Integration

| Area | Paths to connect to the shared resolver or review for explicit direct semantics |
| --- | --- |
| Authorization | The database context loader, bulk held-permission and privilege reads, human/runtime/federated token minting and reconstruction, impersonation, and the legacy role cache. Register the edge table as an authorization fact so a write invalidates claims in the committing transaction. Use the database or an epoch-validated snapshot for inherited authority. The existing role cache invalidates after a flush, so a reader can repopulate it from pre-commit data. |
| Role-bound access | App, form, and agent readers, workflow and MCP discovery/execution, and their SDK and worker-local equivalents. Check list, detail, and invoke parity. Review built-in identity checks individually. |
| Tables | Document get, query and count, single and batch create/update/delete, import/export, the access-check recorder and replay, and subscribe plus per-message reauthorization. Use one target-aware policy principal for each decision. |
| Files | REST and SDK list/read/write/delete, editor and signed URL issue/finalize paths, manifests, file subscriptions, the deferred move worker, and policy probe/record/replay. Check each candidate scope separately when a read can fall back across scopes. Workspace files use named repository permissions. A signed URL already issued by object storage has its own expiry. An exact-path move accepted at enqueue can run later under today's contract, while numbered destinations are reauthorized in the worker. Decide whether inherited access requires a separate execution-time or immediate-revocation guarantee for these two cases. |
| Guarded mutations | Role permission edits, role assignments and removals, base-role changes/defaults, external-user transitions, SCIM mapping and provisioning, and role deletion. Validate privilege changes through every affected ancestor, including holders and configuration that predate the edge. Direct assignment editors and SCIM ownership checks must read direct rows so they can distinguish grants they can manage from inherited access. |
| Definition lifecycle | Use a single graph service for REST, CLI and MCP writes. Show direct edges and inherited grants on Role Detail, and expose dependents before deleting a role. Git sync currently represents role identity, while Solutions can bind roles to resources. Decide whether Git sync should round-trip edges in the first release and preserve the same validation for any import path that writes them. |

Graph edits can also grant access through a role referenced in a policy
whose role carries zero named permissions. Restrict inclusion writes to
Platform Admins for the first release. Use both policy references and
named permissions when explaining an edit's impact.

The human WebSocket guard already checks the authority epoch before input
or delivery. Apply the expanded facts to that path and use a fresh resolver
for live database-backed principals. An idle socket receives an immediate
revocation notice only if something wakes it up. If that notice is required,
publish after the edge transaction commits. File subscriptions currently
check for a policy at subscribe time and check read access at each changed
path. Verify delivery against fresh role facts even when a narrower file
policy governs the path. [WebSocket authorization](../../api/src/routers/websocket.py)

Build the graph resolver into the same database snapshot used by token
minting. Carry boundaries in the role facts so permission and policy
callers can project them for their targets. Test a role edit racing with
a cache refill or token mint across two committed transactions.
[Token minting](../../api/src/services/authorization/tokens.py) ·
[Role cache](../../api/shared/role_cache.py) ·
[Role writes](../../api/shared/sdk_roles.py)

## Release Gate

Use the resolver in live REST, worker and WebSocket paths before enabling
edge writes. Cover cross-organization and Global isolation, transitive
privilege guards, concurrent updates, token refresh after removal,
positive and negated policies, and file read/write and subscription
revocation. Verify what happens to already issued signed URLs and already
accepted moves against the chosen contract.

## Verification

The final focused run passed 25 tests. The prototype's file and table
integration case took 0.61 seconds in the test body. The pre-existing
WebSocket epoch cases accounted for 48.51 seconds of the run.
API type checks and lint passed. The full backend and frontend suites
were outside the scope of the spike.

```bash
BIFROST_CI_FIXTURES=1 ./test.sh \
  tests/e2e/platform/test_nested_role_policy_spike.py \
  tests/unit/policies/test_functions.py \
  tests/unit/policies/test_file_policies.py \
  tests/unit/policies/test_subscription_logic.py \
  tests/e2e/api/test_websocket.py::TestWebSocketConnection::test_websocket_closes_before_input_or_delivery_after_epoch_change \
  tests/e2e/platform/test_file_websocket_subscriptions.py::test_file_subscription_revoked_after_policy_delete \
  --durations=0 -v
BIFROST_CI_FIXTURES=1 ./test.sh quality api
```
