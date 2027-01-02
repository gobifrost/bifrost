# Human Authentication Upgrades

## Organization and Session Lifetime Upgrade

Use the normal Compose update or Kubernetes rolling update from v2.4.0.
The bundled API serves MCP too. Keep the usual backup and record your image
digests and database revision. No manual shutdown is required. Fresh installs
need no preflight.

### Existing accounts

The migration checks accounts automatically before changing the session
schema. To identify exceptions ahead of time on v2.4.0, run the
[account check](../../api/alembic/versions/20270114_reconcile_admin_membership.sql)
from the target release against the existing database. For the bundled Compose
stack, run this from the target source directory using the existing project:

```sh
docker compose exec -T postgres psql -X -v ON_ERROR_STOP=1 -U bifrost -d bifrost \
  -c 'BEGIN READ ONLY' -f - -c 'ROLLBACK' < api/alembic/versions/20270114_reconcile_admin_membership.sql
```

For an external database, run the same file using a read-only connection.
Keep returned user IDs private. An empty result requires no action. If the
check returns IDs or initialization reports accounts requiring review, use
the preceding API to verify each person's intended organization and effective
grants. Assign their home through authorized user management. Resolve role
conflicts explicitly, repeat the check and resume the upgrade. Never promote
someone based on a legacy administrator flag. The migration rechecks under
lock and moves verified administrators without a home to the provider
organization. Global identities and system accounts keep their scope.

On v2.4.0, the profile form hides the organization field for administrators.
For a reviewed local administrator, an authorized platform admin can send
`PATCH /api/users/{user_id}` with only `organization_id` set to the verified
provider organization ID. Leave roles untouched and verify the effective
grants afterward. For managed accounts, use the managing connection.

If Compose has replaced the old API when initialization stops, restore the
previous version with `docker compose up -d` using your recorded image pins.
Verify sign-in before correcting accounts. If initialization reports a lock
timeout, inspect blocking transactions in PostgreSQL. Allow the transaction
to finish and retry initialization. The migration limits each lock wait to
five seconds.

### Rolling update

1. Update the stack normally. Complete the rollout across all API replicas
   and any separately hosted MCP servers before changing the session limit.
   Check image digests and readiness on every serving path.
2. Confirm browser sign-in and refresh, then approve fresh CLI and MCP
   connections. Restart any approval that expired during the rollout.
   Approvals issued by a different server version cannot be exchanged safely.
3. Existing sessions retain earlier refresh expirations and receive a fixed
   deadline 30 days from migration. During overlap, older servers can issue
   sessions only up to that deadline or an earlier active session deadline
   for the same person. Older servers can still mint access tokens with their
   original lifetime. Allow those tokens to expire after replacing the last
   old server before relying on full enforcement.
4. New sign-ins on upgraded servers use the limit in Settings → Security →
   Authentication. Changing the limit does not reset existing deadlines.
   Upgraded servers enforce the original deadline on refresh and derived
   sessions. When an old server handles both approval and redemption it
   cannot verify the source session. The database still caps refresh expiry
   as described above. Complete the rollout promptly.

### Rollback

Prefer a forward repair. For an immediate application rollback to v2.4.0,
retain the upgraded database. Its fixed compatibility deadline continues
running during rollback. Verify sign-in, refresh and role assignments.
Finish the forward upgrade before the 30-day deadline. After that deadline,
old servers cannot create sessions. Use a compatible image for recovery.
Do not routinely downgrade the database. Reversing the migrations loses
session deadlines and restores legacy write behavior. It does not restore
removed privileges or previous organization assignments. A database reversal
requires a separate recovery plan including revocation of affected sessions.

## Original 2.0 Transition

This section describes the durable human-session semantics in 2.0. Stable
1.4.1 upgrades directly; there is no intermediate token-release image. The
normal-image-update compatibility target and remaining release gates are in
[Upgrading From 1.4.1 to 2.0](stable-2-upgrade.md). The implementation/coverage ledger is
[Authentication Consolidation](../plans/2026-10-30-authentication-consolidation.md).

## Required Maintenance Boundary

**Do not activate PR2 with an ordinary rolling API deployment.** An old API accepts
legacy human flags without checking the epoch. During mixed serving, it can
accept a credential the new API has revoked; it also cannot accept the new human
claim format. A new Postgres migration alone does not prevent that bypass.

1. Select the immutable PR2 release image and record the currently running image
   identities. Confirm dependencies are healthy and a recovery plan is available.
   Inventory deployed V2 Apps and record active artifact/SDK provenance for
   verification. Existing supported SDK2 bundles do not require a rebuild.
2. Block API ingress and drain all API requests and WebSocket connections. Include
   direct API endpoints and separately exposed MCP endpoints, not just the web
   frontend. Stop old serving APIs before allowing new ones to issue credentials.
3. Apply the forward migrations. Session-table creation and the users authority
   trigger extension have one-second lock/statement caps. A timeout rolls back
   the upgrade; diagnose the holder and retry while traffic remains blocked.
4. Start the selected new API build. Verify every serving replica and every
   exposed MCP mount uses the same selected PR2 validation code; no old human
   issuer or validator may remain reachable behind ingress. Use deployment image
   digests, not a moving tag or a successful migration, as build evidence.
5. Verify existing V2 Apps with their original active deployment. SDK2 bundles
   keep live subscriptions through the host's serialized refresh and a transient
   retry; they do not require source or an SDK rebuild to remain supported.
   Optional automatic SDK updates use the existing maintenance setting and
   retained-source safety checks. See [Application SDK Updates](application-sdk-update.md).
6. Restore ingress after the homogeneous serving fleet is verified. Every
   person signs in again in browsers, CLI and MCP clients. Passwords, enrolled
   MFA and passkeys are retained; legacy access JWTs and Redis-only refresh
   credentials are not migrated or accepted.
7. Verify login/MFA, a normal request, refresh rotation, logout/revoke-all, MCP
   reconnect and WebSocket reconnect against the selected build. A used or
   revoked refresh must fail. Password changes and administrative MFA resets
   sign out every human session.

Once activated, rolling back below PR2 is unsupported. Old code can resurrect
legacy credentials it still trusts, even after the new session registry revoked
all families. Keep the new validation in a repair build. A lower-version disaster
recovery needs a separately reviewed revocation plan; do not casually rotate the
platform secret because it also protects stored encrypted credentials.

## Credential Semantics

Browsers, CLI and MCP intentionally share one human access/refresh credential
class and JWT audience. A refresh family has a stable session ID, a single
current JTI hash, expiry and revocation state in Postgres. Either human refresh
adapter can redeem it. Human eligibility and current grants are reevaluated at
mint; per-request authorization checks the primary global epoch. No Redis copy
of cheap Postgres facts is used.

Session mutation happens after the candidate minter has released its own snapshot
connection. The locked user/session recheck decides whether rotation can commit;
revocation and epoch bump commit together. An authority write between candidate
mint and commit merely makes that candidate refresh-required on its first use.

Runtime refresh is a different, live-run-bound credential. Workflow API keys,
launcher enrollment HMAC, embed/MFA/state/impersonation and Solution preview
capabilities keep their scoped verification boundaries. None redeems as a human
session.

## Browser Transport

The same signed JWT travels in Authorization headers and HttpOnly cookies.
Compressed human claims normally fit one cookie. Larger credentials use an
integrity-bound manifest and ordered cookie fragments of at most 3600 bytes;
this changes transport, not authority. Signature, exact schema, expiry and epoch
validation still apply after reassembly. Missing or mismatched fragments fail
closed. Cookie expiry follows JWT expiry; unreferenced fragments are inert.

Total proxy header limits still apply. Monitor the shared encoded-token size
warning above 6144 bytes; do not claim that fragmenting a cookie removes proxy
header limits. Configure proxy limits consistently with supported workloads.

Browser refresh requires the Web Locks API in a supported secure context. If
unavailable, the client refuses rotation instead of performing an unsafe unlocked
single-use refresh. Normal browser WebSockets use HttpOnly cookies. A socket
checks its original credential before each protected input or delivery; epoch
change or expiry closes it so the client refreshes and reconnects. No protected
message is delivered using an ended session.

## Retention

New human session issuance prunes the same user's expired families. Expired rows
for users who never sign in again remain a tracked operational retention gap.
Use the shared platform maintenance/job infrastructure if a global bounded
retention task is added; do not create a parallel feature-specific worker.
