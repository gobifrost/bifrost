# Bifrost Integrations Platform

MSP automation platform built with FastAPI and React.

Keep the shared instructions in `AGENTS.md` and `CLAUDE.md` byte-identical. Update both files together when changing shared guidance. The `Codex repo-local skills` section belongs in `AGENTS.md`.

## Codex repo-local skills

This repository keeps repo-maintenance skills under `.claude/skills/`. Codex agents should treat these as repo-local skills when the task matches their descriptions:

- `.claude/skills/bifrost-issues/SKILL.md`
- `.claude/skills/bifrost-debug/SKILL.md`
- `.claude/skills/bifrost-release/SKILL.md`
- `.claude/skills/bifrost-testing/SKILL.md`
- `.claude/skills/bifrost-secupdate/SKILL.md`
- `.claude/skills/bifrost-secaudit/SKILL.md`
- `.claude/skills/bifrost-documentation/SKILL.md`
- `.claude/skills/bifrost-copilot-cowork-package/SKILL.md`

Do not treat `.claude/skills/bifrost-build` or `.claude/skills/bifrost-setup` as repo-local Codex skills here. Those are package/plugin-managed global Bifrost skills.

## Contribution Eligibility

Before creating or proposing an issue, PR, or public reply, read CONTRIBUTING.md's Contribution Scope and, for security or hardening, SECURITY.md. Record the eligible basis and concrete evidence: actual use, an explicit maintainer request, or a verified security finding. Keep unsolicited non-security audit discoveries private even if reproducible or accompanied by a patch. Obtain deliberate review before publication. A maintainer may delegate that review and publication for routine, bounded work. New contributions outside the delegated scope require maintainer review. Existing scoped instructions and grants still govern authorized work; eligibility is not implementation or merge authority.

When acting under delegated maintainer authority, follow CONTRIBUTING.md to select existing, independently verified maintenance submissions and carry them through repair, focused tests, required reviews, merge and verification. You may select bounded housekeeping without a defect report or separate invitation. Verify reachability and external compatibility, retain coverage of active paths and test equivalent behavior under CONTRIBUTING.md. Record evidence for the decision. Prioritize verified security repairs privately. Measure performance risks on representative workloads. Reserve new features, UI decisions and breaking changes for maintainer discussion. Preserve explicit holds and all required GitHub checks and approvals.


## Completing delegated work

Stay within the assigned scope. A review or investigation ends with its requested findings. For an authorized repair, own the work through verification of the requested outcome. A plan, a local patch, an unfinished test or a failed first approach leaves work outstanding.

- Before ending a turn, compare GitHub with the requested outcome. If any listed next step is still authorized and executable, perform it now. A separate workflow run needs its own verified result. A PR watch only covers PR activity. Keep private work on its approved delivery path and preserve disclosure holds.
- Diagnose routine failures, try another compatible approach and complete every independent check before escalating. Wait for local commands and inspect their results. For pending PR checks or reviews, use the native PR watch when available and resume on its event. Recheck the head and the actual GitHub state after each change.
- Verify affected callers and contracts. Measure performance-sensitive changes before and after on a representative workload. Prefer a durable compatible fix. Preserve confidentiality, holds, required reviews and branch protections.
- If blocked, preserve the work and report the exact gate, evidence and smallest decision needed. Distinguish local, staged, merged and released work. Verify the final state before claiming completion.

## Worktree rule (CRITICAL)

All changes — features, fixes, refactors, doc edits — must be made in a git worktree, never directly on `main` (or any shared branch) in the primary checkout. If a task is about to modify files and the current working directory is the primary `bifrost` checkout, stop and create or enter a worktree first. Use `EnterWorktree` (or `git worktree add .claude/worktrees/<name>`). The only edits permitted on `main` are ones the user explicitly requests be made there.

## Long-running platform jobs (CRITICAL)

`PlatformJob` is the canonical system for durable, non-workflow work that can
outlive an HTTP request. Read
[`docs/architecture/platform-jobs.md`](docs/architecture/platform-jobs.md)
before adding or changing background work.

- Use a platform job for user-initiated platform operations that need durable
  status, progress, retries, cancellation, deduplication, or resource
  protection.
- Do **not** create a feature-specific job table, worker/container, status
  contract, status endpoint, WebSocket event, or browser polling loop. Extend
  the platform-job definition, registry, runner policy, and shared transports.
- The UI receives platform-job progress through the existing notification
  WebSocket system. The CLI may poll the shared
  `/api/platform-jobs/{job_id}` endpoint with short requests.
- Workflow and agent execution still use the execution worker infrastructure.
  Short request-scoped work remains synchronous. Recurring scheduler triggers
  may enqueue platform jobs when their units of work need this durability.
- Existing bespoke job systems are migration candidates, not templates for new
  work. If the shared platform-job system cannot express a requirement, propose
  an extension to it instead of building a parallel system.

Keep this section identical in `AGENTS.md` and `CLAUDE.md`.

## Org scoping (CRITICAL)

If you are touching code that reads or writes anything with an `organization_id` column, **read `api/src/repositories/README.md` before you write code.** That file is the single source of truth.

The short version:

- Every execution-resolution entity (Config, Table, OAuth tokens, etc.) goes through `OrgScopedRepository`. There is exactly one cascade primitive and it lives in the base class. Do not write inline `WHERE organization_id == x OR organization_id IS NULL` queries in routers — the lint test catches this.
- The scope resolver is `api/shared/scope_resolver.py::resolve_effective_scope`. Four rules: UNSET → caller's default org; explicit `None` → bypass-only (global); caller's own org → always allowed; any other UUID → bypass-only. UNSET and explicit `None` are NOT the same. **"Bypass" means `is_platform_admin OR is_provider_org`** — two independent flags, either of which grants cross-org/global scope (a platform admin in any org, OR a non-admin member of the provider org). Don't collapse it to "platform admin only." See `api/src/repositories/README.md` ("Why two independent bypass flags?") for the full table.
- Two repository methods: `get(name=...)` returns one row with cascade-and-override; `list()` returns the cascade union (and applies role filter when the repo was constructed with a regular user). User-ness lives on the repository instance, not the method.
- Identity entities (Organization, User, UserRole, OAuthAccount, AuditLog) do NOT go through this pattern. They belong to an org but are never resolved by name with cascade.
- MCP authenticates as the user directly and does not follow the engine-sentinel pattern.

When in doubt, read the README. When you find yourself reinventing the cascade or the resolver, stop and use the canonical version.

## Spinning up the dev environment and connecting

Use this whenever you need a running Bifrost instance to exercise — clicking around, screenshots, browser testing, or driving the API directly via the CLI. Always do this from the worktree, not the primary checkout.

1. **Boot and own the stack** from the worktree root in a terminal you can keep open:
   ```bash
   ./debug.sh up
   ```
   After readiness, the command prints the `Open:` URL and streams logs as the foreground owner. In another terminal, `./debug.sh status` can retrieve the URL and login details. Under netbird mode (default when `NETBIRD_SETUP_KEY` is set), `Open:` is an ephemeral public HTTPS URL issued by `netbird expose`; `Private:` shows the peer's mesh-only URL. Under port mode, `Open:` is `http://localhost:<port>`.

2. **Connect via the CLI** from an isolated scratch directory outside the repo (not the worktree, not `~`). This keeps `.env`/credentials out of the source tree and lets you install the API-matched CLI without disturbing the user's global `bifrost` install:
   ```bash
   mkdir -p /tmp/bifrost-cli-<name>
   cd /tmp/bifrost-cli-<name>
   python3 -m venv .venv
   .venv/bin/pip install --quiet --upgrade pip
   .venv/bin/pip install --quiet "<API_URL>/api/cli/download/bifrost-cli.tar.gz"
   ```
   The download endpoint serves the build matching the running API; installing this version avoids the version-mismatch warning that otherwise short-circuits subcommand output.

3. **Log in** inside the scratch directory using password-grant. This stores credentials globally under the stack URL and writes only `BIFROST_API_URL` to the scratch directory's `.env`, so subsequent commands there select the correct credentials automatically:
   ```bash
   ./.venv/bin/bifrost login --url <API_URL> --email dev@gobifrost.com --password <PASSWORD_FROM_DEBUG_STATUS>
   ```
   The default email is `dev@gobifrost.com`; use the password printed by `./debug.sh status`. Netbird-mode stacks generate a strong per-worktree password because they are publicly reachable. Port-mode stacks retain `password`. MFA is disabled for the seeded debug user.

4. **Drive the API** with `./.venv/bin/bifrost <entity> <command> ...`. Use `--help` on any subcommand. Browser testing goes against the URL from step 1.

Tips:
- If a CLI command appears to succeed silently, run the matching `list` to verify — version-mismatch warnings can otherwise mask failures (do not pipe to `/dev/null` blindly).
- The netbird sidecar can transiently drop the peer; if connections start failing, re-check `./debug.sh status` and re-fetch the URL.
- For seeding entities to exercise a UI change (e.g. enough apps/agents to make a page overflow), use `bifrost apps create`, `bifrost agents create`, etc., from this same scratch venv.

## Technologies

-   **Backend**: Python 3.11 (FastAPI), SQLAlchemy, Pydantic, PostgreSQL, Redis
-   **Frontend**: TypeScript 4.9+, React, Vite
-   **Storage**: PostgreSQL (data and work dispatch), Redis (cache/sessions)
-   **Infrastructure**: Docker, Docker Compose, GitHub Actions for CI/CD

## Development Environment (CRITICAL - READ FIRST)

### Everything Runs in Docker

**Development happens inside Docker containers, not on the host machine.**

Start the development stack (per-worktree isolated):
```bash
./debug.sh             # Foreground dev-stack owner: boot, print URL + login, then stream logs
./debug.sh status      # Show URL, login, mode (port or netbird)
./debug.sh down        # Tear down + remove volumes for THIS worktree
./debug.sh logs api    # Follow logs for one service
```

`./debug.sh` derives its Compose project name from the worktree path, so multiple worktrees can run debug stacks in parallel. It is a foreground owner: after readiness it prints the URL and login, streams logs, and removes its containers, networks, volumes, and locally generated debug images on normal exit, Ctrl+C (`INT`), `TERM`, `HUP`, or an essential-service stop. Docker's shared build cache remains reusable. Run `./debug.sh down` from another terminal for explicit cleanup. Port mode uses `dev@gobifrost.com` / `password`; Netbird mode uses the same email with a strong generated per-worktree password. MFA is off.

The default mode allocates a free local port for the client (deterministic per worktree, in 30000-39999). If `NETBIRD_SETUP_KEY` is set in `~/.config/bifrost/debug.env`, the stack boots with a NetBird sidecar that provides both private mesh access and an ephemeral public HTTPS proxy through `netbird expose` — no host ports, durable Admin proxy mapping, or NetBird API key.

**Forcing port mode for browser/Playwright work:** Chrome/Playwright cannot drive netbird stacks (Vite HMR websocket hangs). If your `~/.config/bifrost/debug.env` has `NETBIRD_SETUP_KEY`, run `BIFROST_FORCE_PORT=1 ./debug.sh up` to force port mode for that boot without editing the global config. `env -u NETBIRD_SETUP_KEY ./debug.sh up` does **not** work — `debug.sh` re-sources the global `debug.env` under `set -a`, re-introducing the key.

Stack contains: API (port 8000 internal), Client (port 80 internal), Scheduler, Worker, Postgres, Redis, SeaweedFS. All Bifrost services build from `api/Dockerfile.dev` / `client/Dockerfile.dev` (source build, not public images).

### Hot Reload is Automatic

All services have hot reload - **DO NOT restart containers for code changes**:
- **API**: Uvicorn watches `/app/src` and `/app/shared` - restarts automatically
- **Client**: Vite HMR - updates instantly in browser
- **Scheduler/Worker**: watchmedo monitors Python files - restarts automatically

### Vite Proxies All API Requests

The client at `localhost:3000` proxies `/api/*` to the API container. This means:
- Access the app at `http://localhost:3000` (not 8000)
- Type generation works from `client/` directory while stack is running
- No CORS issues - everything goes through Vite

### Container Management Rules

| Scenario | Correct Action | Wrong Action |
|----------|---------------|--------------|
| Code changes | Do nothing (hot reload) | Restart containers |
| New Python dependency | `docker compose restart api` | Rebuild everything |
| Database migration | Restart `bifrost-init` (runs alembic), then restart `api` | Restart entire stack |
| Schema changes | Restart api, then `npm run generate:types` | Manual type updates |
| Something broken | Check logs first: `docker compose logs api` | Nuke and restart |

### DO NOT

- ❌ Run `docker compose up` if containers are already running
- ❌ Run pytest directly on host - use `./test.sh`
- ❌ Start a separate uvicorn/vite process outside Docker
- ❌ Restart the entire stack for single-service changes
- ❌ Manually write TypeScript types for API responses

## File Operation Model

| Content type | Write path | Read path | Cache strategy |
|-------------|-----------|----------|----------------|
| All files | S3 `_repo/` via `RepoStorage` | S3 `_repo/` via `RepoStorage` | S3 is source of truth |
| Text files | + `file_index` DB | `file_index` (search only) | Search index, never read content |
| Python modules/workflows | + Redis via `set_module()` | Redis via `get_module()` → S3 fallback | Write-through (warm on write) |
| Compiled app files | S3 `_apps/{id}/preview/` | S3 `_apps/{id}/{preview,live}/` via the bundle routes | No Redis cache; bundle rebuilt on write |

**`get_module()` must NOT be used for non-Python files.** App source reads (TSX, YAML, etc.) go to S3 directly via `RepoStorage.read()`.

### Form & agent inline manifest content — portability design

Form and agent **content lives inline under each UUID** in `.bifrost/forms.yaml` and `.bifrost/agents.yaml`. There are no per-UUID `.form.yaml` / `.agent.yaml` files anymore — the manifest is the source of truth for both identity and content.

The same portability rule still applies: the inline content intentionally **excludes environment-specific fields** (`access_level`, `organization_id`, `roles`, `created_by`, timestamps). Those live on the DB record and on the manifest entry alongside (but distinct from) the portable content. The portable content (fields, prompts, tool bindings, etc.) can be shared with the community or imported across environments without carrying org/role/access assumptions. **Do not add environment-specific fields to the inline manifest serialization** — they belong on the DB entity record / the manifest entry's env-specific section, not the portable content.

## Manifest Serialization & Git Sync (Integration Data)

The git sync system uses a **manifest** (`.bifrost/*.yaml`) to round-trip platform entities between the database and git. The `_resolve_*` methods in `github_sync.py` handle importing manifest data into the DB.

### Key files

| File | Purpose |
|------|---------|
| `api/src/services/manifest.py` | Pydantic models for manifest data (`ManifestIntegration`, `ManifestIntegrationMapping`, `ManifestConfig`, etc.) |
| `api/src/services/manifest_generator.py` | DB → manifest serialization (generates `.bifrost/*.yaml` from DB state) |
| `api/src/services/github_sync.py` | Manifest → DB import (`_resolve_integration`, `_resolve_config`, etc.) + stale-entity cleanup |

### Integration sync: what gets serialized

| Entity | Manifest model | DB model | Natural key for upsert |
|--------|---------------|----------|----------------------|
| Integration | `ManifestIntegration` | `Integration` | `name` or `id` |
| Config schema | `ManifestConfigSchemaItem` (list in integration) | `IntegrationConfigSchema` | `(integration_id, key)` |
| Mappings | `ManifestIntegrationMapping` (list in integration) | `IntegrationMapping` | `(integration_id, organization_id)` |
| Config values | `ManifestConfig` (separate `configs` dict) | `Config` | `id` (UUID) |

### App sync

`ManifestApp` in `.bifrost/apps.yaml` carries all app metadata (name, description, dependencies, access_level, roles). The `path` field points to the app source directory (e.g. `apps/my-app`), which contains only TSX/TS/CSS source code — no metadata files. App npm dependencies are stored in the `Application.dependencies` JSON column in the DB.

## V2 App SDK updates and retained source

The web SDK source of truth is `client/src/lib/app-sdk/`. New V2 builds install a small binding; the instance serves the full prebuilt SDK factory. Every successful build stamps `sdk_package_version`, `sdk_fingerprint`, `sdk_contract_version`, `sdk_built_at`, and `sdk_binding_api_major`. A null major identifies a legacy bundled SDK. For hosted Apps, the fingerprint describes the installed binding; compatible hosted implementation changes take effect on reload without changing App build metadata. Change `sdk-contract.json` only for an intentionally breaking wire change. App-facing breaking changes require an explicit binding-major migration; automatic hosted migrations require their own reviewed declaration. Read `docs/architecture/server-provided-app-runtime.md` before changing delivery or major selection.

Independent V2 deploys and Solution deploys retain sanitized source so the platform can rebuild an App without a full Solution reconciliation. Retained source excludes `.env*`, `node_modules`, build output, caches, and VCS data; never add secrets or generated dependencies to it. An SDK-only rebuild must use the shared `application.sdk_update` PlatformJob, atomically activate its new deployment, and leave Git state, manifests, Solution metadata, and other Solution entities untouched. See `docs/runbooks/application-sdk-update.md` and `docs/runbooks/web-sdk.md`.

### Critical: non-destructive upsert pattern

`_resolve_integration` syncs config schema and mappings using **upsert-by-natural-key** (not delete-all + re-insert):

-   **Why**: `IntegrationConfigSchema` rows are referenced by `Config` rows via FK (`config_schema_id`). Deleting schema rows cascades to Config values set by users in the UI.
-   **Why**: `IntegrationMapping` rows carry `oauth_token_id` set by users via OAuth flow. Deleting and re-creating mappings loses this.
-   **Pattern**: Query existing rows → update matching → insert new → delete removed.
-   **Stale-entity cleanup**: Config rows with a `config_schema_id` (user-set integration values) are excluded from the "delete configs not in manifest" sweep, since their lifecycle is managed by IntegrationConfigSchema cascade.

### When adding new fields to manifest models

1. Add the field to the Pydantic model in `manifest.py` (e.g., `ManifestIntegrationMapping`)
2. Add serialization in `manifest_generator.py` (DB → manifest)
3. Add deserialization in `github_sync.py` `_resolve_*` method (manifest → DB)
4. **For upserted entities**: ensure the new field is included in BOTH the update-existing AND insert-new code paths
5. Write a round-trip unit test in `tests/unit/test_manifest.py` and an E2E test in `tests/e2e/platform/test_git_sync_local.py`

## Keeping CLI, MCP, and manifest in sync

Entity mutations have three parallel surfaces: **CLI** (`bifrost <entity> ...`), **MCP** (`api/src/services/mcp_server/tools/`), and **manifest export** (`.bifrost/*.yaml` via `bifrost sync` / `bifrost export`). All three read from the same `XxxCreate` / `XxxUpdate` Pydantic DTOs via `api/bifrost/dto_flags.py`, so drift is caught by tests rather than review discipline.

**When a DTO changes:**

1. Run the DTO-parity test: `./test.sh tests/unit/test_dto_flags.py`. If it fails, either add the new field to the appropriate CLI command / MCP tool, or add it to `DTO_EXCLUDES` in `api/bifrost/dto_flags.py` with a one-line comment explaining why (UI-managed, out-of-scope, etc.).
2. If the field should round-trip in portable exports, update `api/bifrost/manifest.py` (`ManifestXxx` pydantic models) and the scrub rules in `api/bifrost/portable.py`.
3. Run `./test.sh generate` and commit the result after changing a route, CLI command, MCP tool, SDK surface, access-list entry or `.claude/skills/` file. It rebuilds the skill appendices, operation inventory, access list and Codex mirrors, which CI compares with a fresh build. If the surface counts it prints changed, update them in `api/tests/unit/services/test_operation_inventory.py`.
4. **Run the CLI-contract tripwire: `./test.sh tests/unit/test_contract_version.py`.** It fingerprints every CLI/SDK-consumed DTO (command DTOs + all `src.models.contracts.cli` SDK DTOs, pulled in programmatically). If one changed, the test forces a decision: for a **CLI-impacting/breaking** change (field removed/renamed/retyped, a response shape the CLI parses), raise `MIN_CLI_VERSION` in `api/shared/version.py` to the release containing the compatible CLI, then refresh `EXPECTED_CONTRACT_FINGERPRINT`; for a **compatible additive/cosmetic** change, refresh only the fingerprint. The runtime hard gate is the server-provided minimum CLI version. `CONTRACT_VERSION = 10` is a frozen one-release bridge for older CLIs that shipped while minimum gating was absent; do not continue bumping it. (Pure route renames aren't fingerprinted — they 404 loudly rather than corrupt; the DTO layer catches silent shape breakages.)

**When renaming or reassigning an entity (workflow, table, config):** grep the codebase before committing. Workflows are referenced by `path::func` in forms; tables are referenced by name in workflow SDK calls (`sdk.tables.get("...")`); configs are referenced by key. `bifrost tables update --name` warns on renames but does not block — the author is responsible for a full-workspace search (`rg -n '\b<old-name>\b' apps/ workflows/`) before pushing.

**`.bifrost/` is export-only.** Watch only syncs code (`apps/`, `workflows/*.py`); it does NOT push `.bifrost/` content. Entity mutations go through the CLI (`bifrost orgs create`, `bifrost roles update`, etc.) or MCP. To distribute a packaged set of entities into an org, use **Solutions** (`bifrost solution deploy` / `solution install <zip>`) — the install-scoped, lifecycle-aware successor to the older `bifrost export --portable` / `bifrost import` flow. **`bifrost export` / `bifrost import` were REMOVED** (they predated Solutions and the `--portable` scrub never actually stripped org IDs). For raw `_repo/` workspace movement across environments, use git sync.

**MCP vs REST routers (existing drift):** the MCP tools for `agents`, `forms`, `tables`, `apps`, `events` re-implement router logic and have diverged (different permission models, missing side effects, divergent validation). See `docs/plans/2026-04-18-mcp-router-reconciliation.md` for the catalog and reconciliation sequence. **New MCP tools must be thin HTTP wrappers that call the REST endpoints** (see `api/src/services/mcp_server/tools/roles.py` / `configs.py` / `_http_bridge.py` for the pattern) — no direct ORM access, no repository imports. A unit test (`api/tests/unit/test_mcp_thin_wrapper.py`) enforces this.

## Product Updates

Open every PR as a draft. Its number names the disposition file, and the check
fails on a ready PR without one. Commit the file, then mark the PR ready.

Default to `omit` for bug fixes, hardening, and maintenance, including fixes
that improve errors or restore expected behavior in production. Record the
reason in `product-updates/dispositions/pr-<number>.json` and continue without
drafting copy or asking for approval. Use the [authoring guide in the PR worktree](docs/product-updates-authoring.md)
for meaningful new user-facing features, breaking changes, and required security notices.

## Project Structure

```
api/
├── src/              # FastAPI application
│   ├── routers/      # HTTP endpoint routers (FastAPI APIRouters)
│   ├── services/     # Business logic, algorithms, domain rules
│   ├── repositories/ # Org-scoped data access (see repositories/README.md)
│   ├── models/       # SQLAlchemy ORM (models/orm/) + Pydantic contracts (models/contracts/)
│   ├── jobs/         # Background job workers + schedulers
│   └── main.py       # FastAPI app entry point
├── shared/           # Cross-cutting utilities (scope_resolver, file_paths, version)
├── bifrost/          # Distributable SDK + CLI package
├── alembic/          # Database migrations
└── tests/            # Unit and E2E tests

client/
├── src/
│   ├── services/     # API client wrappers
│   └── lib/
│       └── v1.d.ts   # Auto-generated TypeScript types
└── ...
```

## Project-Specific Rules

### No dead code, no unrequested fallbacks

Never leave dead code, commented-out code, unused helpers, or "just in case" fallback branches behind. Never add a fallback, compatibility shim, or alternate code path that the user did not explicitly ask for — these get forgotten and become latent bugs (see the `multiprocessing.spawn` fallback in `process_pool.py` that silently leaked ~800 MB per pod in production). If you think a fallback might be warranted, **ask first**. When removing a code path, also remove everything that was only reachable from it in the same change.

### Agent summary cost lives in `total_cost_7d`

Summarizer-generated `AIUsage` rows roll up into `AgentStats.total_cost_7d` (the Spend (7d) card). A backfill of N runs will move the card by roughly `N × (avg summarizer cost per run)`. The backfill endpoint (`POST /api/agent-runs/backfill-summaries`) shows a cost estimate up front — runbook at `docs/runbooks/agent-summary-backfill.md`.

### Backend (Python/FastAPI)

-   **Models**: Request/response Pydantic contracts live in `api/src/models/contracts/`; SQLAlchemy ORM models live in `api/src/models/orm/`
-   **Routing**: Create one router file per base route under `api/src/routers/` (e.g., `/discovery` → `discovery.py`)
    -   Sub-routes and related functions live in the same file
-   **Request/Response**: Always use Pydantic Request and Response models
-   **Business Logic**: MUST live in `api/src/services/` (or `api/shared/` for cross-cutting utilities), NOT inline in routers
    -   Routers are thin HTTP handlers only
    -   Complex logic, algorithms, business rules go in service modules
    -   Example: agent execution logic lives in `src/services/agent_executor.py`

### Frontend (TypeScript/React)

-   **Type Generation**: Run `npm run generate:types` in `client/` after API changes
    -   Must run while API is running
    -   Types are auto-generated from OpenAPI spec based on `models.py`
    -   Never manually write TypeScript types for API endpoints
-   **API Services**: Create service files in `client/src/services/` for new endpoints
-   **Scrollable content sizing**: Prefer "content-sized until constrained" for lists, tables, drawers, panels, and other scrollable regions. Let the region size to its contents when short; cap it with available-space `max-height` and apply `overflow-auto` only after it reaches that cap. Avoid `flex-1` / forced full-height scroll containers for short content unless the design explicitly calls for a fill-height workspace. In drawers and dialogs, keep fixed headers/metadata outside the scroller and put `overflow-auto` on the long content region itself.
-   **Copy**: Title Case for anything that isn't a sentence (buttons, headings, tabs, labels, badges, menu items, permission names); sentence case for sentences. See the Copy rule in `DESIGN.md`.

Example service pattern:
```typescript
import { apiClient } from "@/lib/api-client";
import type { components } from "@/lib/v1";

// Re-export types for convenience
export type DataProvider = components["schemas"]["DataProviderMetadata"];
export type DataProviderResponse = components["schemas"]["DataProviderResponse"];

export async function getDataProviders() {
  return apiClient.get<DataProviderResponse>("/api/data-providers");
}
```

### Testing & Quality

-   **Tests**: All work requires tests. Backend logic → unit tests in `api/tests/unit/`. Endpoint/workflow/integration changes → e2e tests in `api/tests/e2e/`. React components → sibling `*.test.tsx` (vitest). User-facing features → happy-path spec in `client/e2e/` (Playwright).
    -   **Functional frontend modules require vitest coverage.** New or modified `.ts` files under `client/src/lib/**` and `client/src/services/**` that export functions (auth helpers, storage adapters, API wrappers, formatters, etc.) need a sibling `*.test.ts` covering the public API. Pure type/constant re-export files and files that only import and re-configure third-party SDKs are exempt. If the module has a cross-tab, cross-window, or storage-boundary concern (like `auth-token.ts`), the test MUST exercise that boundary — a regression that only reproduces with two tabs open is one a future refactor will silently re-introduce otherwise.
    -   **Focused verification is required before opening or queueing a PR.** Run the tests for the changed behavior, affected consumers and contract tripwires, plus the applicable lint and type checks. Include a targeted live-service or browser test when the boundary requires it. Report the commands and outcomes.
    -   **A known failure must receive a durable disposition.** If a broader local or CI run finds a failure outside the scoped set, determine whether it is a regression, product race, leaked state, harness defect, overcomplicated test, or obsolete coverage. Fix the cause, simplify the test, or delete genuinely redundant coverage with a documented replacement. "Unrelated" or "flaky" alone is not a disposition.
    -   **Never rerun until green or mask instability.** Do not add retries, longer timeouts, `skip`, or `xfail`. Reproduce the exposing condition, fix the hypothesized cause, then use repetition only to validate the fix. See `.claude/skills/bifrost-testing/SKILL.md` for the full protocol.
    -   **Prefer simple, durable tests.** Keep one observable contract per test, minimal fixtures, deterministic state, explicit cleanup, and only one useful end-to-end happy path. Move edge cases down to unit/component tests; complexity is not evidence of rigor.
    -   **Expensive backend E2E tests:** Before adding a deploy, install, publish, build, sync, or worker job to a test, follow `.claude/skills/bifrost-testing/authoring-rules.md` → “Expensive backend E2E tests.” Count the jobs and identify the unique cross-process contract each one proves.
    -   **IMPORTANT**: Always use `./test.sh` — each stateful test command owns an isolated Docker stack (PostgreSQL, Redis, SeaweedFS, API, worker), then removes its containers, networks, volumes, and per-worktree image tag when it finishes or is interrupted. Docker's shared build cache remains reusable. Running pytest directly on the host will FAIL for anything touching DB/cache/storage.
    -   **API quality:** `./test.sh quality api` uses and cleans up only its one-off resources; it does not boot the full test stack.
    -   **Test results**: `./test.sh` writes JUnit XML to `/tmp/bifrost-<project>/test-results.xml` on the host (the project name is printed by `./test.sh stack status`) — parse this for pass/fail details instead of grepping stdout.
    -   **Logs**: Container logs are exported to `/tmp/bifrost-<project>/*.log` after test runs (per-worktree, so parallel worktrees don't clobber each other).
-   **Type Checking**: Must pass `pyright` (API) and `npm run tsc` (client)
-   **Linting**: Must pass `ruff check` (API) and `npm run lint` (client)

### Commands

```bash
# Dev stack (per-worktree, foreground owner)
./debug.sh                                         # Boot, print URL, then stream logs until exit/Ctrl+C
./debug.sh status                                  # URL + login
./debug.sh down                                    # Tear down + wipe volumes
./debug.sh logs api                                # Follow one service's logs

# Backend tests (each command boots and tears down its own test stack)
./test.sh                                          # Unit tests only (fast default)
./test.sh unit                                     # Same
./test.sh e2e                                      # Backend e2e
./test.sh all                                      # All backend tests, including slow tests
./test.sh tests/unit/test_foo.py::test_bar -v      # Passthrough to pytest

# Generated files
./test.sh generate                                 # Rebuild every committed file CI checks for freshness

# Client tests (a new worktree needs `(cd client && npm ci)` first)
./test.sh client unit                              # Vitest on host (no stack needed)
./test.sh client e2e                               # Playwright; owns its test stack
./test.sh client smoke                             # Critical zero-retry Playwright merge gate
./test.sh client nightly                           # Full product Playwright suite
./test.sh client docs                              # Documentation screenshot capture
./test.sh client e2e --screenshots                 # Capture screenshots for every test (UX review)
./test.sh client e2e e2e/auth.unauth.spec.ts       # Passthrough to Playwright

# Local CI reproductions
./test.sh pr-preflight                            # Portable CI and security gate on the committed candidate
./test.sh pre-pr                                  # Alias for pr-preflight
./test.sh ci                                      # Full backend + browser suites

# Diagnostics/manual cleanup only (test commands never require these)
./test.sh stack status
./test.sh stack down

# Type Generation (requires dev stack running via ./debug.sh)
# Start ./debug.sh in another terminal; it remains the foreground owner.
(cd client && npm run generate:types)     # Regenerate TypeScript types from API

# Quality Checks
./test.sh quality api                     # Type check + lint Python with one-off resources only
(cd client && npm run tsc)                # Type check TypeScript
(cd client && npm run lint)               # Lint TypeScript
```

**Parallel worktrees:** Each git worktree gets its own isolated test and dev stacks (Compose project names derive from the worktree path), so commands in different worktrees do not conflict.

### Common Workflows

**After adding/modifying Pydantic models:**
1. Make changes to the relevant contract in `api/src/models/contracts/`
2. Hot reload updates API automatically
3. Run `cd client && npm run generate:types`
4. TypeScript types updated in `client/src/lib/v1.d.ts`

**After creating a new migration:**
1. Create migration: `cd api && alembic revision -m "description"`
2. Edit the migration file
3. Restart `bifrost-init` to run alembic: `docker compose restart bifrost-init`
4. Restart API: `docker compose restart api`

**Withdrawing a migration:** never turn an already-applied migration into a no-op without a forward migration that removes what it created. Databases that ran it keep that schema, fresh databases never get it, and later migrations collide with the difference. Fresh-database tests cannot see this, so add a rehearsal that applies the residue to a disposable database at the prior revision and upgrades to head (see `api/tests/e2e/platform/test_builder_residue_migration_rehearsal.py`), and register the tombstone in `api/tests/unit/test_migration_tombstones.py`.

**After adding a Python dependency:**
1. Add to `pyproject.toml` (root) — runtime deps to `dependencies`, test/lint/debug-only deps to `[project.optional-dependencies] dev` (issue #1379: the prod image installs the runtime closure only)
2. Regenerate BOTH locks together (same index snapshot, so shared pins agree): `docker run --rm -v "$PWD":/repo -w /repo python:3.14-slim sh -c "pip install --quiet --require-hashes -r requirements-piptools.lock && pip-compile --generate-hashes --output-file=requirements.lock pyproject.toml && pip-compile --generate-hashes --extra dev --output-file=requirements-dev.lock pyproject.toml"`
3. Rebuild and restart: `docker compose -f docker-compose.dev.yml up --build api`

**Merging main into a long-lived branch:** Two specific gotchas:

1. **`client/src/lib/v1.d.ts` always conflicts.** It's a generated file. Resolve by taking main's version, then regenerating against your running API:
   ```bash
   git checkout --theirs client/src/lib/v1.d.ts
   cd client && OPENAPI_URL=<your-dev-url>/openapi.json npm run generate:types
   cd .. && git add client/src/lib/v1.d.ts && git commit --no-edit
   ```
   Get the URL from `./debug.sh status`. The regen must happen *after* the merge is in place, because it reflects the merged code's schema.

2. **Newly-added Python deps on main break the dev container silently.** If main introduced a new `import` (e.g. `defusedxml`) and your container was built before that dep landed in `requirements.lock`, the API will start failing with `ModuleNotFoundError` after the next restart, and `/openapi.json` will 502. Symptom: regen suddenly can't fetch the schema. Fix:
   ```bash
   docker logs bifrost-debug-<project>-api-1 --tail 20   # confirm ModuleNotFoundError
   docker exec bifrost-debug-<project>-api-1 pip install <missing-pkg>
   docker restart bifrost-debug-<project>-api-1
   ```
   This is a per-container quick fix. The lasting fix is `./debug.sh down` and a fresh `./debug.sh` (which rebuilds against the new lock), but the in-container `pip install` unblocks you in 10 seconds.

## Pre-Completion Verification (REQUIRED)

Before marking work complete, select verification from the actual change surface. The examples below are choices, not a command list to run wholesale:

```bash
# Backend source changed
./test.sh quality api
./test.sh tests/unit/test_relevant_behavior.py -v
./test.sh tests/e2e/path/test_relevant_boundary.py -v  # when a live boundary changed

# Client source changed
(cd client && npm run tsc && npm run lint)
./test.sh client unit src/path/RelevantComponent.test.tsx
./test.sh client e2e e2e/relevant-flow.admin.spec.ts  # when a user journey changed

# API contract changed: in another terminal, run ./debug.sh and leave it foreground
(cd client && npm run generate:types)
```

The selected tests must cover the changed behavior, known consumers, and contract tripwires. During iteration, do not run `./test.sh all`, the full Vitest suite, or the full Playwright suite by default; use targeted coverage to get fast, relevant feedback.

Before opening or queueing a PR, commit the candidate in a clean worktree containing current `origin/main` and pass the focused checks. To catch portable CI and security failures before opening or marking ready a PR, run `./test.sh pr-preflight` on that candidate. Use [Bifrost testing](.claude/skills/bifrost-testing/SKILL.md) for scope and diagnostics. The GitHub merge queue is the authoritative complete-suite gate.

In the final handoff, list the exact checks and tests run, state which broader suites were not run, and disclose any known failure. A known out-of-scope failure must be permanently fixed in the current change or split into a dedicated blocking repair change; it cannot be waived as flaky or left as an unowned follow-up.
