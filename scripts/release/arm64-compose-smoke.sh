#!/usr/bin/env bash
set -euo pipefail

if [[ "$(uname -m)" != aarch64 ]]; then
    echo "The release Compose smoke test requires a native ARM64 runner" >&2
    exit 1
fi

# Generate job-local values. Never print rendered Compose config or container logs.
for key in POSTGRES_PASSWORD SEAWEEDFS_SECRET_KEY BIFROST_SECRET_KEY BIFROST_DEFAULT_USER_PASSWORD; do
    value=$(openssl rand -hex 24)
    printf '::add-mask::%s\n' "$value"
    export "$key=$value"
done
export BIFROST_DEFAULT_USER_EMAIL=compose-smoke@example.com
export BIFROST_USAGE_REPORTING_ENABLED=false

override=$(mktemp)
compose=(docker compose --project-name release-arm64-smoke -f docker-compose.yml -f "$override")

cat > "$override" <<YAML
services:
  init:
    image: "$1"
  api:
    image: "$1"
  worker:
    image: "$1"
  client:
    image: "$2"
YAML

cleanup() {
    local status=$?
    trap - EXIT
    if (( status != 0 )); then
        "${compose[@]}" ps --all >&2 || true
    fi
    "${compose[@]}" down --volumes --timeout 15 || status=1
    rm -f "$override"
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

"${compose[@]}" pull --quiet
images=$("${compose[@]}" config --images | sort -u)
while IFS= read -r image; do
    if [[ "$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$image")" != linux/arm64 ]]; then
        echo "Unexpected platform for $image" >&2
        exit 1
    fi
done <<< "$images"

"${compose[@]}" up --no-build --pull never --wait --wait-timeout 240
curl -fsS --max-time 10 http://127.0.0.1:3000/ | grep -F '<div id="root"></div>'
workers=$("${compose[@]}" ps -q worker)
mapfile -t worker_ids <<< "$workers"
if (( ${#worker_ids[@]} != 2 )); then
    echo "Expected two running Compose workers" >&2
    exit 1
fi
worker_hosts=$(docker inspect --format '{{.Config.Hostname}}' "${worker_ids[@]}" | paste -sd,)
"${compose[@]}" exec -T -e "WORKER_HOSTS=$worker_hosts" api python - \
    < scripts/release/arm64_compose_smoke.py
