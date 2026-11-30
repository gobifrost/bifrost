#!/usr/bin/env bash
# Run the workflow's pinned CodeQL bundle and query configuration locally.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
source .github/codeql/bundle.sh
bundle_url="https://github.com/github/codeql-action/releases/download/codeql-bundle-v${CODEQL_VERSION}/codeql-bundle-linux64.tar.zst"
if [[ "${1:-}" == --bundle-url ]]; then
    printf '%s\n' "$bundle_url"
    exit
fi

install_bundle() (
    if [[ "$(uname -s)/$(uname -m)" != Linux/x86_64 ]]; then
        echo "The portable CodeQL gate requires an x86-64 Linux host." >&2
        return 1
    fi
    local cache_root bundle_dir staging
    cache_root="${XDG_CACHE_HOME:-$HOME/.cache}/bifrost/codeql"
    bundle_dir="$cache_root/$CODEQL_VERSION"
    mkdir -p "$cache_root"
    exec 9>"$cache_root/$CODEQL_VERSION.lock"
    flock 9
    if [[ ! -x "$bundle_dir/codeql/codeql" ]]; then
        staging=$(mktemp -d "$cache_root/install.XXXXXX")
        trap 'rm -rf "$staging"' EXIT
        curl --fail --location --silent --show-error -o "$staging/bundle.tar.zst" "$bundle_url"
        (cd "$staging" && printf '%s  bundle.tar.zst\n' "$CODEQL_LINUX64_SHA256" | sha256sum --check >&2)
        tar --zstd -xf "$staging/bundle.tar.zst" -C "$staging"
        mkdir -p "$bundle_dir"
        mv "$staging/codeql" "$bundle_dir/"
    fi
    printf '%s\n' "$bundle_dir/codeql/codeql"
)

language=python
base=
query=
sarif=
fail=()
while (( $# )); do
    case "$1" in
        --lang) language="${2:?language required}"; shift ;;
        --lang=*) language="${1#*=}" ;;
        --rebuild) ;; # Every invocation extracts the current candidate.
        --changed-only) base=origin/main ;;
        --base) base="${2:?comparison base required}"; shift ;;
        --sarif) sarif="${2:?SARIF path required}"; shift ;;
        --fail-on-alerts) fail=(--fail-on-alerts) ;;
        py/*|js/*|actions/*) query="$1" ;;
        *) echo "Unknown CodeQL argument: $1" >&2; exit 2 ;;
    esac
    shift
done
case "$language" in
    javascript) language=javascript-typescript ;;
    python|javascript-typescript|actions) ;;
    *) echo "Unknown CodeQL language: $language" >&2; exit 2 ;;
esac

codeql=$(install_bundle)
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
sarif="${sarif:-$scratch/results.sarif}"
threads="${BIFROST_CODEQL_THREADS:-2}"
"$codeql" database create "$scratch/db" --source-root="$PWD" --language="$language" \
    --build-mode=none --threads="$threads" --codescanning-config=.github/codeql/codeql-config.yml --quiet
"$codeql" database analyze "$scratch/db" --threads="$threads" --format=sarif-latest \
    --output="$sarif" --quiet
python3 scripts/codeql_changed_lines.py --sarif "$sarif" --base "$base" --query "$query" "${fail[@]}"
