---
name: bifrost-testing
description: Run and write tests for Bifrost. Use when writing or running tests; adding or modifying React components, pages, or user-facing features; debugging failing or flaky tests; before declaring UI or backend work complete. Trigger phrases - "write a test", "run tests", "add a component", "ship this feature", "ready to merge", "test is failing", "flaky", "vitest", "pytest", "playwright".
---

# Bifrost Testing

Workflow for running and writing tests in Bifrost. Covers: stack lifecycle, which command to run when, what tests a new change must include, how to handle failing and flaky tests, and when to do a UX review of new UI.

## Hard Rules (Non-Negotiable)

1. **Never wave away a known failure.** Every test selected for the change must pass. A failure discovered by a broader local or CI run must receive a durable disposition under "Known failures outside the scoped run" below; "unrelated" and "flaky" are diagnoses to investigate, not permission to ignore it.

2. **Never skip tests as a shortcut.** No `@pytest.mark.skip`, `pytest.skip()`, `test.skip()`, `test.only()`, `it.skip()`, `xfail`, or commenting a test out to silence it. A skipped test must be either **fixed** or **deleted** — and delete only if the test is genuinely no longer useful (feature removed, behavior moved, truly redundant). "I'll come back to it" is not a valid reason to skip.

3. **Flaky is a symptom, not a disposition.** Intermittent failures have previously exposed real product races as well as leaked test state. Find the cause. Do not add retries, increase timeouts, or re-run until green.

4. **No silencing.** If a test is noisy, fix the source or delete the test. Don't filter output, don't swallow the failure.

## Test Authoring Rules (Definition of Done for New Work)

### React components → sibling `*.test.tsx`

Every non-trivial React component has a sibling vitest test in the same directory: `Foo.tsx` → `Foo.test.tsx`.

- Test behavior: validation, state transitions, conditional rendering, event handlers.
- Mock hooks and external modules with `vi.mock()` at module level. Don't render the whole app.
- Use `userEvent.setup()` + `screen.getByRole()` / `getByLabel()`. No `data-testid`.
- Reference patterns: `client/src/components/applications/AppReplacePathDialog.test.tsx`, `client/src/components/workflows/WorkflowSidebar.test.tsx`.
- **Exempt:** pure presentational wrappers (`<Card>`, `<PageHeader>`, static icon components, re-exports).

### User-facing features → happy-path Playwright spec

Every user-facing feature has exactly one Playwright spec in `client/e2e/` covering the primary user journey end-to-end against live services.

- Name: `<feature>.<audience>.spec.ts` where audience is `admin`, `user`, or `unauth`.
- Happy path only. Validation errors, permission-denied paths, edge cases belong in vitest.
- Semantic selectors: `page.getByRole()`, `page.getByLabel()`, `page.getByPlaceholder()`. No `data-testid`.
- Condition-based waits: `waitForURL`, `getByRole().waitFor()`, `Promise.race([...])`. Never `page.waitForTimeout()`.

### Backend → unit and/or e2e tests

Already in `CLAUDE.md`:
- Pure logic → `api/tests/unit/`
- Anything hitting API / DB / queue / S3 → `api/tests/e2e/`

See also `authoring-rules.md` alongside this file for expanded examples.
When a test would start a deploy, install, publish, build, sync, or another
background job, follow **Expensive backend E2E tests** in that file before
adding the case. Count the jobs, identify the unique boundary each proves,
and compare its cost with an existing full-path test.

## Workflow

### 1. Command-owned stack lifecycle

Every stateful test command owns its per-worktree Docker stack. It boots the stack before testing and removes containers, networks, volumes, and its per-worktree image tag on success, failure, `INT`, `TERM`, or `HUP`; Docker's shared build cache remains reusable. Do not boot or reset a test stack first: `./test.sh stack up` and `./test.sh stack reset` are intentionally unavailable. `./test.sh stack status` and `./test.sh stack down` remain diagnostics/manual cleanup for a failed or interrupted command.

The legacy `./test.sh ci` command shares one stack across its suites. Preflight runs each job from its own temporary checkout of the same commit.

`./test.sh quality api` uses one-off resources only and does not boot the full stack.

### 2. Which test command?

- Backend logic only → `./test.sh unit` (or `./test.sh tests/unit/test_foo.py -v` for one file)
- Backend with live services → `./test.sh e2e` (or `./test.sh tests/e2e/test_foo.py -v`)
- React component behavior → `./test.sh client unit` (vitest on host, no stack needed)
- Full user flow through UI → `./test.sh client e2e`
- Critical browser gate → `./test.sh client smoke`
- Full product browser suite → `./test.sh client nightly`
- Documentation screenshot capture → `./test.sh client docs`
- All available suites (manual broad run) → `./test.sh all` (backend) + `./test.sh client unit` + `./test.sh client e2e`
- Optional portable CI and security check of a committed PR candidate → `./test.sh pr-preflight` (alias `./test.sh pre-pr`)

Stateful commands begin from their own clean stack. Run the relevant command again after changing migrations; it rebuilds the template database as part of startup.

### 3. Before declaring implementation done: scoped verification

Run the smallest test set that gives direct evidence for the change:

- The tests added or changed with the implementation.
- Existing tests for the changed behavior and its known consumers or contracts.
- The relevant contract tripwires when DTOs, CLI/MCP surfaces, manifests, permissions, storage, scheduling, or other shared boundaries change.
- One targeted live-service or Playwright happy path when the behavior crosses that boundary.

The full backend, Vitest, and Playwright suites are **not** the default iteration loop. Targeted coverage remains mandatory because the broad gate cannot prove the changed behavior was exercised intentionally. In the handoff, list the exact targeted commands run and never imply an unrun suite is green.

Verify the authoring rules above are satisfied for any new code.

### 4. Before opening or queueing a PR: clean candidate + merge queue

Commit the candidate in a clean worktree containing current `origin/main`. Pass focused tests for the changed behavior and affected consumers. Use `./test.sh pr-preflight` only for explicit full-suite requests or diagnosing broad CI failures. Do not wait for a host-wide preflight lock for routine PRs. Use the printed log directory to diagnose failures. A green preflight applies to the tested behavior, dependency versions, and check configuration.

Preflight runs the shared CI commands for lint and types, backend and client unit tests, three E2E shards, Azurite, and the production image smoke checks. It also scans the candidate for changed npm and PyPI advisories and uses the pinned GitHub CodeQL configuration for Python, JavaScript/TypeScript, and Actions. The local CodeQL gate reports findings whose primary location or data flow intersects a changed line. GitHub adds PR diff processing, native Windows coverage, secret-scanning push protection, merge-group construction, signing, and registry publication. Update the version and checksum in `.github/codeql/bundle.sh` together when upgrading CodeQL.

Preflight needs x86-64 Linux, Docker, Python 3, Git, curl, and zstd. The first run downloads tools and builds images. Later runs reuse Docker, package, and CodeQL bundle caches. Use `--jobs 2` on a shared or smaller host. Preflight prints the final commit, per-job wall times and diagnostic paths.

If the queue finds a failure, reproduce it locally, fix the cause under "Known failures outside the scoped run" below, and re-queue — never retry-until-green.

### 5. UX review (conditional, conversation-driven)

**Trigger:** The user is in "I just built a new UI feature, let's write the first Playwright spec and make sure the UX is solid" mode. Signal comes from conversation, not from `git diff`. If unsure, ask once.

**Process:**
1. Write the Playwright spec covering the happy path.
2. `./test.sh client e2e --screenshots <spec-file>`
3. After the spec passes, Read each screenshot under `client/playwright-results/` (or `client/test-results/` — check the Playwright config) and report layout / spacing / contrast / alignment issues.
4. Iterate: tweak the component → rerun → re-review until the user signs off.

**Skip when:** bugfixes, backend changes, routine pre-merge sanity checks. Most runs do not need a UX review.

### 6. Known failures outside the scoped run

A scoped change may be complete without running every suite. If a broader local run or CI later finds another failure, however, the failure becomes owned work and must be classified from evidence:

1. Capture the exact failure, logs, and test order or concurrency conditions. Do not start with blind reruns.
2. Run the failing test alone, then reproduce the condition that exposed it (for example, after a suspected neighbor or under the relevant concurrency). A pass in isolation does not prove the failure is harmless.
3. Choose a permanent outcome:
   - **Regression caused by the change:** fix the product and add or strengthen the scoped regression test.
   - **Real product race or nondeterminism:** fix the product boundary and preserve a deterministic regression test.
   - **Leaked test state or harness defect:** make the test own its cleanup or fix isolation at the narrowest safe layer.
   - **Overcomplicated or duplicated test:** simplify it to one stable contract, move edge cases to unit/component tests, and retain at most the useful end-to-end happy path.
   - **Obsolete or redundant signal:** delete the test and document which remaining test covers the behavior, or why the behavior no longer matters.
4. Validate the fix under the condition that previously failed. Repetition is acceptable after a hypothesized fix to demonstrate stability; it is not acceptable as a way to fish for a green run.

If the repair is bounded, make it in the current change. If it is substantial and unrelated, split it into a dedicated blocking repair change rather than expanding the feature indefinitely. The scoped feature can be reported as implemented, but it must not be merged through a red required gate and the failure must not be left as an unowned follow-up.

Diagnostics:
- Logs per service: `/tmp/bifrost-<project-name>/*.log` (per-worktree).
- JUnit on the host: `/tmp/bifrost-<project>/test-results.xml` (`./test.sh stack status` prints the project name).
- To isolate a test, run it alone: `./test.sh tests/e2e/path/test_foo.py::TestClass::test_method -v`.

### 7. Prefer simple tests

Test complexity is a liability, not evidence of rigor. Prefer one observable contract, minimal fixtures, deterministic state, explicit cleanup, and the lowest test layer that can catch the regression. An end-to-end test should prove the primary integration or user journey, not reproduce every validation rule and edge case already covered below it.

When simplifying or deleting a test, preserve its unique behavioral signal. Do not preserve incidental implementation assertions merely because they already exist.

For a new or changed E2E case that takes at least 2 seconds, run it with
`--durations=0` and inspect setup, call, and teardown time. Report whether the
time is spent in test setup, ordinary requests, or a background job; use a
direct service/database test for isolated edge cases. Treat 2 seconds as a
review trigger, not a pass/fail threshold. See **Expensive backend E2E tests**
in `authoring-rules.md` for the full decision rule.

## Definition-of-Done Checklist

Before declaring work complete, every box must be checked:

- [ ] New non-trivial React component has a sibling `*.test.tsx`
- [ ] New user-facing feature has a happy-path Playwright spec
- [ ] Backend logic has a unit test; endpoint/workflow changes have an e2e test
- [ ] No new `skip`, `xfail`, `.only`, or commented-out tests introduced
- [ ] Targeted suite green for the changed surface
- [ ] Worktree clean and based on current `origin/main` before opening or queueing a PR
- [ ] Exact test commands and unrun broader suites reported honestly
- [ ] Every known out-of-scope failure has a durable fix or a dedicated blocking repair change
- [ ] UX review done if new UI was built

If any box is unchecked, keep working. Do not declare done.

## What This Skill Is Not

Not a coverage-threshold enforcer. Not a pixel-diff tool. Not a lint for pure refactors. It's a workflow guide with hard rules on what matters: red tests, skipped tests, and missing coverage on new code.
