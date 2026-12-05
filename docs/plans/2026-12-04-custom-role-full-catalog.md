# Custom Roles Can Grant the Full Permission Catalog (#1567)

Status: approved by Jack 2026-12-04 for implementation and a PR. Merging is not authorized; ask first.

| | |
|---|---|
| Issue | gobifrost/bifrost#1567: a custom role can't be given `workflows.readwrite` |
| Executor | Codex, the owner of this triage thread (the dispatcher's Sol medium selection) |
| Worktree / branch | `.claude/worktrees/custom-role-full-catalog`, `fix/1567-custom-role-full-catalog` |
| Baseline | `origin/main` `317f575e1` |
| Design owner | Claude in the triage thread. Ask questions there; don't invent semantics. |

## Problem

`PUT /api/roles/{role_id}/permissions` saves only two hard-coded sets:

- identity permissions (`IDENTITY_PERMISSION_DOMAINS`, R3a #879);
- the User baseline (`USER_BASE_PERMISSIONS`, custom base roles #1264).

That leaves 54 of the catalog's 78 permissions outside the editor, `workflows.readwrite` among them. This is an unfinished rollout, not a policy. The permission catalog already says these are granted "through an admin-assigned role at a specific boundary."

## Decisions (settled; don't reopen)

1. **Every catalog permission is editable on a custom role except two.** `*` stays exclusive to the built-in Platform Admin role. `secrets.read` stays on the built-in Secrets Reader path: it can't be added in the editor, and a custom role that already holds it keeps it as a read-only row.
2. **No new exceptions.** `repository.*`, `code.execute`, `platform.*`, `artifacts.*.all` and `privilegedaccess.readwrite` are all editable.
3. **The existing privileged-access checks are the control, unchanged:**
   - `replace_identity_permissions` requires platform-wide `privilegedaccess.readwrite` when the resulting set, or the effective set of any role that includes this one, is privileged;
   - `set_role_permissions` / `assert_role_permissions_allowed` refuse to make a role privileged when it has external holders, is a configured default base role, or is managed by an identity provider;
   - assignments of privileged roles keep `role_assignment_requires_privileged_access`.

   Don't weaken, duplicate or reimplement any of them. New permissions flow through them automatically because `PRIVILEGED_PERMISSIONS` already lists them.
4. **Boundaries decide where a grant applies, not the editor.** Platform-only permissions take effect only through a Platform-boundary assignment. The evaluator already enforces this (`evaluator._covers`). Who may place which boundary is not changing (`user_role_assignments.check_boundaries`). Don't add a holder restriction for Platform-boundary custom roles.
5. **Old clients keep working.** The existing request fields `permissions` (identity) and `runtime_permissions` keep their exact semantics, and the response keeps `identity_permissions` and `runtime_permissions`. An older UI or script must never erase grants it doesn't know about.

## API contract

`api/src/models/contracts/role_assignments.py`. These changes are additive only.

**Response (`RolePermissionsResponse`):** add

```python
grantable_permissions: list[RolePermissionItem]
# Every permission a custom role may hold through this editor, held or not:
# the full catalog vocabulary minus "*" and "secrets.read". Empty `editable`
# for built-in roles.
```

**Request (`RolePermissionsUpdate`):**

- `permissions: list[str] | None = None`. Required → optional is compatible.
- `grants: list[str] | None = None` replaces every grantable permission with exactly this list. All other held permissions (for example `secrets.read`) are kept.
- Validation: supply exactly one of `grants`, or `permissions` (optionally with `runtime_permissions`). Anything else is 422. `runtime_permissions` without `permissions` is also 422, matching what old clients always send.

**Vocabulary** lives in one function, `grantable_permissions()`, in `api/src/services/role_permissions.py`, built the same way as `identity_permissions()`:

- every `build_catalog()` action for every domain;
- the narrower permissions in `NARROWER_PERMISSIONS`;
- the User baseline;
- minus `WILDCARD_PERMISSION` and `DECRYPT_PERMISSION`.

The identity and runtime vocabularies must be subsets of it. Add a unit test that pins this and checks that `secrets.read` and `*` are absent.

**Service:** generalize `replace_identity_permissions` so the `grants` path computes `resulting = (held - grantable) | grants`. Then run the same privileged gate, `set_role_permissions` and audit event. Rename the function only if every caller moves with it. Keep one code path, not two parallel functions.

Regenerate `client/src/lib/v1.d.ts`. Run `tests/unit/test_dto_flags.py` and `tests/unit/test_contract_version.py`. This is additive, so refresh only the fingerprint. Don't change `MIN_CLI_VERSION` unless the tripwire shows a CLI-parsed shape changed. No CLI or MCP surface edits role permissions today; don't add one.

## Catalog copy

The permission catalog descriptions in `api/src/models/contracts/permissions.py` must match the new behavior. Several still reserve these grants for Platform Admins:

| Domain | Update the description to say |
|---|---|
| `platform` | Platform admins, or a privileged role assigned at the Platform boundary. |
| `artifacts` (`.all`) | Platform admins, or a privileged role, never the User base role or the Platform Operator role. |
| `repository` (`who_should_hold`, if it says platform admins only) | Platform admins, or a privileged role assigned at the Platform boundary. |
| `code` | Keep the existing wording: admin-level trust, Platform boundary, never User or Platform Operator. Its description already allows delegation. |
| `secrets` | Unchanged. |

Follow the Copy rule in `DESIGN.md`. Fix any tests that pin the old strings.

## UI: `client/src/components/roles/RolePermissionsPanel.tsx`

Keep the panel's existing structure: areas, search, held and inherited display, the privileged mark, the "not enforced yet" note on areas, the error and loading states, and **Use User Defaults**. Then:

1. **Every domain is editable** when `canEdit` is true and the server marks the permission `editable` in `grantable_permissions`. Decide editability **per permission, not per domain**. The current domain-wide `.every(...)` check that turns a whole domain read-only must go.
2. **Controls per domain**, from the permissions it offers:
   - a level radio group of None, then whichever of Read Basic, Read and Read and Write exist (generalize the existing `identityControl`);
   - a checkbox for each verb permission (Run, Publish, Deploy, Impersonate Users, Execute Code, and so on) and each `.all` variant, labeled with the catalog `names` entry.

   A domain with an editable and a non-editable permission shows the non-editable one with the existing `HeldValue` treatment.
3. **Scope label:** show a small badge, using the existing badge pattern, from the catalog `scope`: `platform_wide` → **Platform**, `per_organization` → **Organization**, `varies` → nothing. Explanatory copy is one sentence in the existing section intro: "Platform permissions take effect only when the role is assigned at the Platform boundary."
4. **Save** sends `{ grants: [...selected].sort() }` with the full draft, and only that field. Remove the identity and runtime split in draft state; one `Set<string>` draft replaces `draft` and `runtimeDraft`. Use User Defaults sets the User-baseline permissions in that draft and leaves all others as they are.
5. Privileged choices keep the existing `PrivilegedMark` and the existing protected-user notice. If the server returns 403 or 409, show its message in the existing save-error alert. Don't pre-check `privilegedaccess.readwrite` on the client.
6. `secrets.read`, if held, appears as held, not editable. `*` never appears as a choice.

No other layout changes. If something isn't covered here, ask instead of designing it.

## Tests

Keep one observable contract per test. Follow `.claude/skills/bifrost-testing/SKILL.md`.

**Backend unit tests** (`api/tests/unit/test_role_permissions_service.py`, `test_identity_authorization.py`):

- `grantable_permissions()` is the catalog minus `*` and `secrets.read`, and is a superset of the identity and runtime sets.
- `grants` saves `workflows.readwrite` on a custom role. `secrets.read`, if already held, survives a `grants` save that omits it.
- `grants` containing `*` or `secrets.read` returns 422.
- A privileged grant (for example `repository.readwrite`, `code.execute`) without `privilegedaccess.readwrite` returns 403. With it, the save succeeds.
- The old `permissions` and `runtime_permissions` request still leaves non-identity, non-runtime grants untouched (regression for decision 5).
- Mixed or empty request shapes return 422.
- Replace `test_non_identity_permissions_are_refused`: it encodes the behavior this change removes. Keep its built-in-role and identity-path assertions where they still hold.

**Backend E2E**, one happy path, in the existing role or workflow-access e2e area (see `api/tests/e2e/api/test_workflow_access_panel.py` for fixtures):

1. Make a custom role with `workflows.readwrite` through `PUT /api/roles/{id}/permissions` with `grants`.
2. Assign it to a non-admin user at Org A.
3. That user can make the workflow write call the issue describes in Org A, and gets 403 for the same call in Org B.

Don't add deploy or build jobs.

**Client:**

- `RolePermissionsPanel.test.tsx`: a non-identity domain is editable; per-permission editability; verb and `.all` checkboxes; save sends only `grants`; Use User Defaults keeps other choices; the Platform scope badge renders.
- Playwright `client/e2e/roles.detail.admin.spec.ts`: extend the existing happy path to grant `workflows.readwrite` and see it after a reload. Don't add a new spec file.

**Checks:**

- `./test.sh quality api`
- `(cd client && npm run tsc && npm run lint)`
- the targeted unit, E2E, vitest and Playwright runs above
- the DTO and contract tripwires
- `generate:types` against this worktree's stack

## Product Updates

This is user-visible. Add `product-updates/dispositions/pr-<number>.json` with a **draft** entry: "Custom roles can now grant any permission in the catalog; privileged permissions still require Privileged Access." Jack approves the prose. Follow `docs/product-updates-authoring.md`.

## Out of scope

- Changing who may place Platform or Managed Organizations boundaries.
- Changing the privileged-permission list.
- Built-in role permission sets.
- Any new CLI or MCP command.
- Other permission rules in the evaluator.
- Retiring the old request fields.

## Blockers: stop and report

- An existing check would need weakening for a test to pass.
- A catalog permission turns out to have no meaning on a role, such as a permission checked only for an execution token.
- The contract tripwire demands a `MIN_CLI_VERSION` bump.
- Any failure outside the scoped set. Give it a disposition per CLAUDE.md, not a retry.

## Report

Append progress and the final report to this file under `## Progress`: the commands run with their results, the files changed, deviations, and open questions. Open the PR with the repo template and link #1567. Don't merge.

## Progress

### Implementation

- Verified the supplied worktree and baseline `317f575e1`, linked issue #1567 to the T3 thread, and committed the approved plan first in `bc93b884c`.
- Added the full-catalog save to the existing role permission service. Both request shapes use its original privilege gate, protected-holder checks, and audit event. Legacy saves replace only their vocabulary. The role assignment and evaluator code required zero changes.
- Jack confirmed that higher radio levels should select the available lower levels. The panel uses one grant draft, with the User defaults shortcut updating only the baseline subset. Verb and All permissions have independent checkboxes.
- Switched the workflow-access E2E fixture to the public permissions endpoint. The test user lives in Org B so the denial there proves a missing permission on a reachable workflow. The same user can update an Org A workflow through the custom grant.
- Type generation used this worktree's debug stack. The status output exposed its temporary login credential, and I stopped the public NetBird sidecar after type generation.

### Local verification

| Command | Result |
|---|---|
| `./test.sh quality api` | Passed. Pyright reported zero issues and Ruff passed. |
| `./test.sh tests/unit/test_role_permissions_service.py tests/unit/test_identity_authorization.py tests/unit/authorization/test_evaluator.py tests/unit/test_dto_flags.py tests/unit/test_contract_version.py tests/e2e/api/test_workflow_access_panel.py -v --durations=0` | 219 passed, including 15 workflow-access E2E tests. The new cross-org case took 0.06 seconds in its call and queued zero jobs. Both tripwires passed with the existing contract fingerprint and `MIN_CLI_VERSION`. The first invocation was refused before collection because API quality owned the test-stack lock. This run started after quality released it. |
| `(cd client && OPENAPI_URL=<worktree-debug-url>/openapi.json npm run generate:types)` | Passed. The generated diff is limited to the role permission contract and route descriptions. The generator warned about existing application route templates that differ only by parameter name. |
| `(cd client && npm run tsc && npm run lint)` | Passed using Node 26, with lint within the existing warning budget. |
| `./test.sh client unit src/components/roles/RolePermissionsPanel.test.tsx` | 22 passed. |

The first targeted Playwright run passed setup and two of three role-detail cases. The new persistence assertion reached sign-in on reload. The trace showed a 200 role-permissions PUT, then a session refresh aborted by reload and two 401 refresh responses. The save now awaits its existing authorization invalidation before the success toast. The test still reloads immediately after success.

### Final report

- `./test.sh client e2e e2e/roles.detail.admin.spec.ts` passed after the save began awaiting the authorization refresh. All three role-detail cases and global setup passed. The client type, lint, and 22 focused Vitest checks passed again with that change.
- `python3 scripts/product_updates.py validate-event --event-path <pr-event.json> --content-dir product-updates --schema product-updates/schema.json --dispositions product-updates/dispositions.json` passed for the draft disposition and an open PR event.
- `git diff origin/main...HEAD --check` passed, and `git ls-remote origin refs/heads/main` confirmed the baseline before opening [PR #1569](https://github.com/gobifrost/bifrost/pull/1569). The PR links #1567 with `Fixes #1567`.
- Verification covered the focused suites in this plan. The full backend, Vitest, and Playwright suites and the all-in-one preflight were outside this run.

#### Files changed

| Area | Files |
|---|---|
| API | `api/src/models/contracts/permissions.py`, `api/src/models/contracts/role_assignments.py`, `api/src/routers/roles.py`, `api/src/services/role_permissions.py` |
| Backend tests | `api/tests/unit/test_role_permissions_service.py`, `api/tests/unit/test_identity_authorization.py`, `api/tests/e2e/api/test_workflow_access_panel.py` |
| Client | `client/src/components/roles/RolePermissionsPanel.tsx`, `client/src/hooks/useRoles.ts`, `client/src/lib/v1.d.ts` |
| Client tests | `client/src/components/roles/RolePermissionsPanel.test.tsx`, `client/e2e/roles.detail.admin.spec.ts` |
| Delivery | `product-updates/dispositions/pr-1569.json` and this plan |

The scoped browser run prompted the authorization refresh ordering change in the save hook. The existing backend guards remained in force throughout both save paths. The only open decision is Jack's approval of the draft Product Updates summary.

### Permissions editor revision after preview

Jack asked for a flat permissions list closer to a scope picker. The Permissions tab now lists one permission per row with its scope. A checkbox changes exactly one grant, replacing the earlier radio levels and their cumulative selection. Search puts matches on permission names and keys ahead of matches found only in catalog descriptions.

Use User Defaults now sits next to search and save. Privileged and inherited status appears on the relevant row. The protected-account explanation appears while adding a privileged grant. The Permissions tab hides the generic resource-assignment hint from the role header.

The revision changes the client and its tests. Both legacy and full-grant API contracts, the authorization checks, and Product Updates approval still follow the implementation above.

- `./test.sh client unit src/components/roles/RolePermissionsPanel.test.tsx src/pages/RoleDetail.test.tsx` passed, with 28 tests across two files.
- `(cd client && npm run tsc && npm run lint)` passed under Node 26.
- `./test.sh client e2e --screenshots e2e/roles.detail.admin.spec.ts` passed all three role-detail cases and setup against the revised editor.
- `./test.sh client e2e --screenshots e2e/roles.detail.admin.spec.ts -g 'members adds and removes a user'` passed the save, reload, and search ordering check. The browser capture shows the checked workflow write permission beside its Organization scope.

### Compact resource rows

After the second preview, Jack asked for descriptions and a denser layout. The catalog now gives each resource one row with its existing description, scope, and a compact group of individually selectable grants. Search still prioritizes permission-name and key matches. Privilege and inheritance markers stay beside the grant they describe.

- `./test.sh client unit src/components/roles/RolePermissionsPanel.test.tsx` passed all 17 tests.
- `(cd client && npm run tsc && npm run lint)` passed under Node 26.
- `./test.sh client e2e --screenshots e2e/roles.detail.admin.spec.ts -g 'members adds and removes a user'` passed setup and the role case. The browser capture shows the Workflow description and the persisted write grant in the same resource row.

### Merge authorization

The maintainer authorized the merge after reviewing the compact layout. The canonical disposition records the two-sentence Product Update previously presented in the thread. `scripts/product_updates.py validate-event` passed with a normalized merge-group event for this PR, and `scripts/product_updates.py validate` passed against the frozen inventory.
