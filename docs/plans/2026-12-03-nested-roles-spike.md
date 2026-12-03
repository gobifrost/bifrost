# Nested Roles

## Delivery

Role Detail exposes direct Includes, reverse Included By, and effective
roles. The Permissions tab shows inherited permissions as read-only.
The CLI provides `bifrost roles inclusions <role>`,
`bifrost roles include <role> <included-role>`, and
`bifrost roles exclude <role> <included-role>`. Both role references
accept names or UUIDs. The Python SDK and MCP use the same REST operations.

An inclusion is deployment-local authorization state. Git sync and
Solution packages continue to bind resources by role. Their manifest
does not write the inclusion graph. A role participating in an inclusion
must be detached before the role can be deleted, including through Git
sync. This keeps role deletion from implicitly changing inherited access
outside the Platform Admin mutation. PostgreSQL enforces the reference.

Bring participating API and worker instances to the role-inclusion build
before creating edges. PostgreSQL advances the authorization epoch when
an edge changes. REST, SDK and socket delivery then use refreshed authority
or a current database projection. File URLs issued before revocation use
their signed expiry. Exact-path file moves admitted at enqueue use the
existing move contract, and numbered destinations check current policy in
the worker.

[Shared role resolver](../../api/shared/role_membership.py) ·
[Inclusion service](../../api/src/services/role_inclusions.py) ·
[Policy projection](../../api/src/services/access_check_policies.py)

## Data model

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

## Policy Semantics

- For named permissions, evaluate each inherited permission at the
  boundary of its originating assignment. A custom base role supplies
  inherited permissions at the home boundary.
- For existing `has_role` predicates, keep the direct-role facts they
  depend on and add only inherited memberships applicable at the policy
  target. The legacy ID/name check can match a direct role outside its
  assignment boundary where the caller independently has reach. Scoping
  existing direct checks would change positive and negated policies, so
  it needs a separate compatibility decision. Resolve against the table's owning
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
| Files | REST and SDK list/read/write/delete, editor and signed URL issue/finalize paths, manifests, file subscriptions, the deferred move worker, and policy probe/record/replay. File policy decisions project roles for each candidate resource scope and isolate custom claims by organization and Solution. Workspace files use named repository permissions. |
| Guarded mutations | Role permission edits, role assignments and removals, base-role changes/defaults, external-user transitions, SCIM mapping and provisioning, and role deletion. Validate privilege changes through every affected ancestor, including holders and configuration that predate the edge. Direct assignment editors and SCIM ownership checks must read direct rows so they can distinguish grants they can manage from inherited access. |
| Definition lifecycle | REST, CLI and MCP write through the same graph service. Role Detail shows direct dependencies. Git sync validates linked roles before deleting a role definition. Solution access summaries resolve inherited holders at the entity's scope. |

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

The original temporary-table prototype supplied role facts directly to
the file policy engine. Production file policy evaluation now resolves
those facts through the database. The replacement test uses the actual
role tables and the same target projection that table, file, and resource
consumers use. It covers a Global file policy document applied to two
independent organization targets, role removal, and negated table policy
behavior. [Production tests](../../api/tests/e2e/api/test_role_inclusions.py)
