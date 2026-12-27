#!/usr/bin/env bash
set -e
source "$(dirname "$0")/test_helpers.sh"

# Case: called inside repo should return deterministic hash
name1=$(compute_project_name "$(git rev-parse --show-toplevel)")
name2=$(compute_project_name "$(git rev-parse --show-toplevel)")
[[ "$name1" == "$name2" ]] || { echo "FAIL: hash not deterministic: $name1 vs $name2"; exit 1; }
[[ "$name1" =~ ^bifrost-test-[a-f0-9]{8}$ ]] || { echo "FAIL: bad format: $name1"; exit 1; }

# wait_for_service should time out promptly against a non-existent service
WAIT_MAX_ATTEMPTS=1 result=$(wait_for_service docker-compose.test.yml no-such-service true 2>&1 || true)
[[ "$result" == *"not ready after 1 attempts"* ]] || { echo "FAIL: wait_for_service timeout message, got: $result"; exit 1; }

# compute_project_name should yield different hashes for different paths
hash_a=$(compute_project_name "$(git rev-parse --show-toplevel)")
# A plain directory, because an exported source tree has no .git.
tmp_dir=$(mktemp -d)
hash_b=$(compute_project_name "$tmp_dir")
rm -rf "$tmp_dir"
[[ "$hash_a" != "$hash_b" ]] || { echo "FAIL: same hash for different worktrees: $hash_a"; exit 1; }

# stack_is_up should return non-zero quickly for a non-existent project.
# (No rows from ps → bail after the 2-attempt fast path.)
start=$(date +%s)
stack_is_up bifrost-test-nonexistent-${RANDOM} docker-compose.test.yml >/dev/null 2>&1 && \
    { echo "FAIL: stack_is_up returned success for non-existent project"; exit 1; }
end=$(date +%s)
elapsed=$((end - start))
[ "$elapsed" -lt 4 ] || { echo "FAIL: stack_is_up took ${elapsed}s for missing project (expect <4s fast bail)"; exit 1; }

echo "PASS: all"
