# Testing Guide for Bifrost

## Two-Tier Test Structure

```
tests/
├── unit/           # Fast tests of one module or boundary
│   ├── engine/     # Execution engine unit tests
│   ├── services/   # Service layer unit tests
│   └── ...
├── contract/       # API contract tests, run with the unit tests
├── integration/    # App bundler tests, run with the unit tests
├── e2e/            # Tests requiring Docker stack (DB, Redis, S3)
│   ├── engine/     # Engine tests that need process execution
│   ├── platform/   # Platform service tests with real DB
│   ├── mcp/        # MCP protocol tests
│   ├── api-integration/  # API endpoint tests with real HTTP
│   └── ...
└── fixtures/       # Shared test fixtures
```

## Quick Start

```bash
# ALWAYS use test.sh - it manages Docker dependencies
./test.sh                                 # Run unit tests (fast default)
./test.sh unit                            # Same as above
./test.sh e2e                             # Run e2e tests
./test.sh all                             # Unit + e2e (mirrors CI)
./test.sh tests/e2e/platform/test_sdk_from_workflow.py  # Pass through to pytest
./test.sh all --coverage                  # Run with coverage report
```

Each stateful test command boots its isolated stack and removes its containers, networks, and volumes when it finishes or is interrupted. Combined commands share one stack internally. Logs and JUnit results remain under `/tmp/bifrost-<project>/`.

**Do NOT run pytest directly** - integration tests need Docker infrastructure.

## Test Tiers

### Unit Tests (`tests/unit/`)
- Test business logic in isolation
- Mock external services; use `db_session` when the behavior is a real query
- `./test.sh unit` also runs `tests/contract/` and `tests/integration/`, and
  skips tests marked `slow`

### E2E Tests (`tests/e2e/`)
- Test with real database, message queue, and services
- Docker stack started by `test.sh`
- Includes platform service tests, API endpoint tests, engine execution tests
- Marker: `@pytest.mark.e2e`

## How test.sh Works

- `./test.sh unit` runs everything under `tests/` except `tests/e2e/`
- `./test.sh e2e` runs `tests/e2e/` against the running API and worker
- `./test.sh all` runs both in one stack, including `slow` tests

## Key Fixtures

### Session-scoped (shared across all tests)
- `setup_test_environment` - Sets env vars, creates workspace dirs
- `async_engine` / `async_session_factory` - SQLAlchemy async engine

### Function-scoped (fresh per test)
- `db_session` - Database session with automatic rollback
- `mock_redis` - Mock for unit tests
- `cleanup_workspace_files` - Workspace file cleanup

### Auth fixtures (`tests/fixtures/auth.py`)
- `create_test_jwt()` - Generate test JWT tokens
- `auth_headers()` / `org_headers()` - Request headers with auth

## Best Practices

1. Use `./test.sh` to run tests, never raw pytest
2. Mark tests: `@pytest.mark.unit` or `@pytest.mark.e2e`
3. Unit tests mock external services; e2e tests use real infrastructure
4. Each test gets fresh state via `db_session` rollback
5. Create data via fixtures, not direct SQL
