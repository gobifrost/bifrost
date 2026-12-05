#!/bin/bash
# Generate TypeScript types from OpenAPI spec
#
# Usage:
#   ./scripts/generate-types.sh
#   API_URL=http://localhost:8000 ./scripts/generate-types.sh
# Set OPENAPI_URL to override the full schema URL.
#
# Prerequisites:
#   - API must be running (docker compose up or local)
#   - Node.js and npm must be available

set -e

api_url="${API_URL:-http://localhost:8000}"
schema_url="${OPENAPI_URL:-${api_url%/}/openapi.json}"
MAX_RETRIES=30
RETRY_INTERVAL=2

echo "Waiting for the OpenAPI schema..."

for i in $(seq 1 $MAX_RETRIES); do
    if curl --fail --silent --location --output /dev/null -- "$schema_url"; then
        echo "OpenAPI schema is ready."
        break
    fi

    if [ $i -eq $MAX_RETRIES ]; then
        echo "Error: OpenAPI schema not available after $MAX_RETRIES attempts" >&2
        exit 1
    fi

    echo "Attempt $i/$MAX_RETRIES - waiting ${RETRY_INTERVAL}s..."
    sleep $RETRY_INTERVAL
done

echo "Generating TypeScript types..."
cd "$(dirname "$0")/../client"
OPENAPI_URL="$schema_url" npm run generate:types

echo "Types generated successfully at client/src/lib/v1.d.ts"
