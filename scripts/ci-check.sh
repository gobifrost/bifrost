#!/usr/bin/env bash
# Portable CI job entry points. Invoke from a checkout of the candidate.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

case "${1:-}" in
    pins)
        python3 api/scripts/check_github_action_pins.py --verify-versions
        ;;
    lint)
        python3 -m unittest \
            scripts.test_e2e_shard scripts.test_preflight scripts.test_dependency_advisories \
            scripts.test_generate_types scripts.test_sync_codex_skills \
            scripts.test_codeql_changed_lines scripts.test_stack_lifecycle scripts.test_memory_sampler \
            scripts.test_stable_2_upgrade_rehearsal scripts.test_stable_2_upgrade_population
        bash scripts/lib/test_stack_lock_test.sh
        python3 scripts/sync_rewst_migration_client.py --check
        python3 -B -m unittest scripts.test_rewst_extraction
        PYTHONPATH=examples/rewst-migration python3 -B -m unittest discover -s examples/rewst-migration/tests
        python3 scripts/check_skill_mirrors.py
        python3 -m venv .venv
        ./.venv/bin/pip install --require-hashes -r requirements-dev.lock
        ./.venv/bin/pip install --require-hashes -r requirements-pyright.lock
        (cd api && ../.venv/bin/ruff check . && ../.venv/bin/pyright)
        node --test scripts/test_dependabot_product_updates.cjs scripts/test_dependabot_alert_lookup.cjs scripts/test_dependabot_maintenance.cjs
        (cd examples/rewst-migration/apps/rewst-migration && npm ci --ignore-scripts && npm test)
        (cd client && npm ci && npm run tsc && npm run lint)
        ;;
    client-unit)
        (cd client && npm ci && npm test)
        ;;
    unit)
        export BIFROST_CI_FIXTURES=1
        exec ./test.sh unit
        ;;
    e2e-shard)
        files=$(python3 scripts/e2e_shard.py --shard-id "${2:?shard number required}" --total "${3:?shard count required}")
        test -n "$files"
        mapfile -t shard_files <<< "$files"
        export BIFROST_CI_FIXTURES=1
        exec ./test.sh "${shard_files[@]}" -v --durations=50
        ;;
    azure)
        export BIFROST_CI_FIXTURES=1
        export BIFROST_TEST_OBJECT_STORAGE_PROVIDER=azure_blob
        export BIFROST_TEST_AZURITE=1 BIFROST_TEST_AZURE_BLOB_RESET=1
        export BIFROST_AZURE_BLOB_ACCOUNT_URL=http://azurite:10000/bifrostcontract
        export BIFROST_AZURE_BLOB_ACCOUNT_NAME=bifrostcontract BIFROST_AZURE_BLOB_CONTAINER=bifrost-test
        export BIFROST_AZURE_BLOB_AUTH=account_key
        # Public Azurite fixture key. This account exists only in the test stack.
        export BIFROST_AZURE_BLOB_ACCOUNT_KEY=MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=
        exec ./test.sh tests/e2e/platform/test_object_storage.py -v --durations=0
        ;;
    browser)
        export BIFROST_CI_FIXTURES=1 BIFROST_TEST_USE_CLIENT_IMAGE=1
        exec ./test.sh client smoke
        ;;
    api-candidate)
        docker run --rm --env "EXPECTED_VERSION=${3:?candidate version required}" \
            --entrypoint python "${2:?candidate image required}" \
            -c "import os; from shared.version import get_version; from src.main import app; assert app is not None; assert get_version() == os.environ['EXPECTED_VERSION']"
        ;;
    advisories)
        python3 scripts/dependency_advisories.py "${2:?comparison base required}"
        ;;
    *)
        echo "Usage: $0 {pins|lint|client-unit|unit|e2e-shard|azure|browser|api-candidate|advisories}" >&2
        exit 2
        ;;
esac
