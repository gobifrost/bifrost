#!/usr/bin/env bash
# Run on a fresh hosted runner. The production file uses fixed names and ports.
set -euo pipefail
cd "$(dirname "$0")/../.."
[[ $(uname -m) == aarch64 ]]
export COMPOSE_FILE=docker-compose.yml:scripts/release/arm64_images.yml
export COMPOSE_PROJECT_NAME="arm64-smoke-${GITHUB_RUN_ID:?}-${GITHUB_RUN_ATTEMPT:?}"
export RELEASE_API_IMAGE="${1:?API image required}" RELEASE_CLIENT_IMAGE="${2:?client image required}"
export BIFROST_USAGE_REPORTING_ENABLED=false BIFROST_DEFAULT_USER_EMAIL=compose-smoke@example.com

for key in POSTGRES_PASSWORD SEAWEEDFS_SECRET_KEY BIFROST_SECRET_KEY BIFROST_DEFAULT_USER_PASSWORD; do
    value=$(openssl rand -hex 24)
    echo "::add-mask::$value"
    export "$key=$value"
done

cleanup() {
    # Container state is useful on failure. Avoid printing credentials or response bodies.
    docker compose ps --all || true
    docker compose down --volumes --timeout 15
}
trap cleanup EXIT

docker compose pull --quiet
images=$(docker compose config --images | sort -u)
while read -r image; do
    platform=$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$image")
    echo "$image $platform"
    [[ $platform == linux/arm64 ]]
done <<< "$images"

docker compose up --wait --wait-timeout 240 --no-build --pull never
curl -fsS --max-time 10 http://127.0.0.1:3000/ | grep -F '<div id="root"></div>'
docker compose exec -T postgres psql -U bifrost -d bifrost -Atc 'SELECT version_num FROM alembic_version' | grep .
docker compose exec -T redis redis-cli ping | grep -Fx PONG

mapfile -t workers < <(docker compose ps -q worker)
[[ ${#workers[@]} == 2 ]]
hosts=$(docker inspect --format '{{.Config.Hostname}}' "${workers[@]}" | paste -sd,)
docker compose exec -T -e "WORKER_HOSTS=$hosts" api python - < scripts/release/arm64_compose_smoke.py

docker compose ps --all --format json | jq -es '
    (map(.Service) | sort) == ["api","client","init","pgbouncer","postgres","redis","seaweedfs","worker","worker"]
    and all(.[];
        if .Service == "init" then .State == "exited" and .ExitCode == 0
        elif .Service == "client" or .Service == "seaweedfs" then .State == "running"
        else .State == "running" and .Health == "healthy" end)'
