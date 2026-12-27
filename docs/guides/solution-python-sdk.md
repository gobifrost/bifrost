# Publish a Python API from a Solution

A workflow can await a function from another installed Solution without creating a second workflow execution. Use this for synchronous operations such as a batch write. Keep using `workflows.execute` when the work needs its own execution ID, schedule, or independent lifecycle.

## Publish a module

Declare the Python module in `bifrost.solution.yaml`.

```yaml
slug: bifrost-docs
name: Bifrost Docs
module_name: bifrost_docs
exports:
  records: modules/api/records.py
```

The optional `module_name` defaults to a Python identifier derived from the slug. The display name can change independently. Treat the published module name, export names, signatures and results as your compatibility contract. An install cannot claim another published module name in the same scope.

Mark each public async function in the declared file. Helpers remain private. Accept and return JSON values.

```python
from bifrost import export, tables

@export
async def upsert(records: list[dict]) -> dict:
    """Write up to 100 rows keyed by their stable source IDs."""
    if not 1 <= len(records) <= 100:
        raise ValueError("Expected 1 to 100 records")
    rows = [{"id": row["source_id"], "data": row["values"]} for row in records]
    written = await tables.upsert_batch("records", rows)
    return {"processed": written.count}
```

Apply your own checks for roles, record visibility and editable fields before writing customer data. This example assumes a table that already enforces the required policies.

## Discover an installed SDK

Open the SDK tab on the Solution detail page to see signatures and copy import examples. The CLI can inspect the same installation and generate an editor stub. Put the stub in your type checker's search path outside the deployed workspace so it does not shadow the virtual import.

```bash
bifrost solution sdk discover bifrost-docs
bifrost solution sdk stubs bifrost-docs --output typings/solutions/bifrost_docs.pyi
```

Use `--no-allow-sdk-access` on `solution create`, `solution install` or `solution install-repo` to disable calls at creation. Upgrades retain the installation setting. Change it from Solution settings or with `solution update`.

## Call from a workflow

```python
from solutions.bifrost_docs import records

result = await records.upsert([
    {"source_id": "halo-west:123", "values": {"name": "Office switch"}}
])
```

Python resolves a real `solutions` package or workspace directory first. If your project owns that name, or if a migration must select a specific installation, use the explicit binding.

```python
from bifrost import solutions

docs = await solutions.bind("bifrost-docs", installation_id=install_id)
result = await docs.records.upsert(batch)
```

The import and binding are lazy. The worker checks access on invocation. An organization installation takes precedence over a global one. A disabled, ambiguous or inaccessible target fails closed. An explicit installation ID must match the slug and be within reach. The worker pins the selected installation and checks source hashes during the execution. If an upgrade interrupts a call, reconcile completed writes before resuming.

## Understand access and failures

- **SDK access** controls calls to published exports. Disabling inbound access still allows those calls when SDK access is enabled. It prevents ordinary direct cross-install resource lookups.
- **Caller permissions** stay in effect. An export gets the target's resource namespace and the original workflow's permission limits. The original user and acting user remain distinct. A caller cannot borrow the target's administrator role.
- **Target resources** include the target's tables, files and Python imports. Shared workspace lookup follows the target's outbound setting. Config and integration values follow existing instance and organization rules.
- **Execution** uses a clean worker process for each call. Calls share the parent deadline. Cancellation ends outstanding work, but cannot undo committed writes. Avoid cyclic calls. Use stable source IDs, check batch outcomes and retry only operations known to be safe.
- **Audit** records the function, target, execution, identity, duration and outcome. The call does not create a second history row. Exceptions are sanitized. Return explicit, safe per-item outcomes for recoverable errors.

For credentials, declare string arguments with `@export(sensitive=("password",))` and wrap the value in `bifrost.SecretString` before passing it. Generate or retrieve the secret inside the workflow. Ordinary workflow inputs are persisted before the call. Never put plaintext in workflow parameters, return values, debug messages or exception text. Have the function store the credential through the intended encrypted store and return only an opaque reference. The decorator does not encrypt data written by the function.

## Roll out and verify

Upgrade the API and workers together, apply the database migration, and deploy the publishing Solution before deploying its consumers. Existing Solutions expose no functions until a deployment declares exports. Installers can turn off SDK access without redeploying. A disabled SDK rejects new calls and further resource requests from active exports. Inbound and outbound settings still control ordinary resource access.

Run the isolated benchmark from the platform repository with `./test.sh tests/e2e/platform/benchmark_solution_sdk.py -s`. It deploys a Docs-style publisher and a migration workflow, each with its own `records` table and same-named Python helper. The workflow submits 100 batches of 100 synthetic assets, then awaits one credential write and readback using the test stack's encrypted configuration store. The reported batch time excludes installation and credential handling. Expect one workflow execution and 101 invocation audit entries. The fixture never contacts Halo or a live Docs installation.

The worker accepts JSON requests and responses up to 16 MiB each. It refuses recursive calls, chains beyond eight Solution installations, and forks under memory pressure. There is a limit of 32 simultaneous export processes per launcher. Callers should treat an interrupted call as having an unknown write outcome. No automatic retry occurs.
