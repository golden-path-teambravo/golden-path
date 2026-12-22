#!/usr/bin/env bash
# Offline integration test: real Git branches, mocked GitHub API and PRs.
set -euo pipefail

ROOT=$(git rev-parse --show-toplevel)
TEST_DIR=$(mktemp -d)
trap 'rm -rf "$TEST_DIR"' EXIT

export GITHUB_WORKSPACE="$TEST_DIR/workspace"
export RUNNER_TEMP="$TEST_DIR/runner"
export MOCK_PR="$TEST_DIR/pr.json"
export MOCK_PROGRESS="$TEST_DIR/progress.json"
export MOCK_PROGRESS_WRITES="$TEST_DIR/progress-writes"
export MOCK_PROGRESS_ENDPOINT="repos/golden-path-teambravo/golden-path/issues/70/comments"
export EXPECTED_PR_URL="https://github.com/golden-path-teambravo/golden-path/pull/123"
export GH_TOKEN="workflow-token"
export PR_TOKEN="platform-app-token"

mkdir -p "$GITHUB_WORKSPACE" "$RUNNER_TEMP" "$TEST_DIR/bin" \
  "$TEST_DIR/seed/terraform/foundation/ecr-services"
ln -s "$ROOT/scripts" "$GITHUB_WORKSPACE/scripts"

cat > "$TEST_DIR/bin/gh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
# Git and PR operations must use the App token; progress must use the workflow token.
case "$1" in
  auth|pr) expected="platform-app-token" ;;
  api) expected="workflow-token" ;;
  *) expected="" ;;
esac
if [[ "$GH_TOKEN" != "$expected" ]]; then
  echo "gh $1 used the wrong token" >&2
  exit 1
fi
case "$1 $2" in
  "auth setup-git") ;;
  "pr list")
    if [[ -e "$MOCK_PR" ]]; then cat "$MOCK_PR"; fi
    ;;
  "pr create")
    [[ ! -e "$MOCK_PR" ]]
    if [[ "${MOCK_FAIL_PR:-false}" == true ]]; then
      echo "Simulated ECR PR creation failure" >&2
      exit 1
    fi
    body=""
    while [[ $# -gt 0 ]]; do
      if [[ "$1" == "--body" ]]; then
        body="$2"
        shift
      fi
      shift
    done
    [[ -n "$body" ]]
    jq -cn --arg url "$EXPECTED_PR_URL" --arg body "$body" \
      '{url:$url,state:"OPEN",body:$body}' > "$MOCK_PR"
    echo "$EXPECTED_PR_URL"
    ;;
  "api --method")
    case "$3" in
      GET)
        [[ "$4" == "$MOCK_PROGRESS_ENDPOINT?per_page=100&page=1" ]]
        if [[ -e "$MOCK_PROGRESS" ]]; then cat "$MOCK_PROGRESS"; else echo '[]'; fi
        ;;
      POST)
        [[ "$4" == "$MOCK_PROGRESS_ENDPOINT" && ! -e "$MOCK_PROGRESS" ]]
        jq -ce '[{id:1,user:{login:"github-actions[bot]"},body:.body}]' > "$MOCK_PROGRESS"
        jq '.[0]' "$MOCK_PROGRESS"
        echo POST >> "$MOCK_PROGRESS_WRITES"
        ;;
      PATCH)
        [[ "$4" == "repos/golden-path-teambravo/golden-path/issues/comments/1" ]]
        [[ -e "$MOCK_PROGRESS" ]]
        jq -ce '[{id:1,user:{login:"github-actions[bot]"},body:.body}]' > "$MOCK_PROGRESS"
        jq '.[0]' "$MOCK_PROGRESS"
        echo PATCH >> "$MOCK_PROGRESS_WRITES"
        ;;
      *) echo "Unexpected progress operation" >&2; exit 1 ;;
    esac
    ;;
  *) echo "Unexpected gh command" >&2; exit 1 ;;
esac
EOF
chmod +x "$TEST_DIR/bin/gh"
export PATH="$TEST_DIR/bin:$PATH"

cp "$ROOT/terraform/foundation/ecr-services/test-service.json" \
  "$TEST_DIR/seed/terraform/foundation/ecr-services/"
git -C "$TEST_DIR/seed" init -q -b main
git -C "$TEST_DIR/seed" config user.name "ECR Test"
git -C "$TEST_DIR/seed" config user.email "test@example.invalid"
git -C "$TEST_DIR/seed" config commit.gpgsign false
git -C "$TEST_DIR/seed" add .
git -C "$TEST_DIR/seed" commit -qm "test: initialise fixture"
git clone --quiet --bare "$TEST_DIR/seed" "$TEST_DIR/remote.git"

SERVICE=ticket70-ecr-test
BRANCH="feat/ecr-request-$SERVICE"
TARGET="terraform/foundation/ecr-services/$SERVICE.json"

run_once() {
  rm -rf "$GITHUB_WORKSPACE/ecr-platform"
  git clone --quiet "$TEST_DIR/remote.git" "$GITHUB_WORKSPACE/ecr-platform" || return $?
  git -C "$GITHUB_WORKSPACE/ecr-platform" config commit.gpgsign false || return $?
  bash "$ROOT/scripts/provisioning/propose_ecr_request.sh" 70 "$SERVICE" links \
    "golden-path-teambravo@363236741/$SERVICE@1000"
}

check_progress() {
  (
    cd "$ROOT"
    python3 -m scripts.provisioning.request_progress read 70
  ) | jq -e --arg url "$EXPECTED_PR_URL" '
    .steps.ecr_request_created.status == "succeeded" and
    .steps.ecr_request_created.reference == $url
  ' >/dev/null
  [[ "$(cat "$MOCK_PROGRESS_WRITES")" == "POST" ]]
}

run_once
check_progress
FIRST_SHA=$(git -C "$TEST_DIR/remote.git" rev-parse "refs/heads/$BRANCH")
run_once
check_progress
SECOND_SHA=$(git -C "$TEST_DIR/remote.git" rev-parse "refs/heads/$BRANCH")
[[ "$FIRST_SHA" == "$SECOND_SHA" ]]
[[ "$(git -C "$TEST_DIR/remote.git" diff --name-only main "$BRANCH")" == "$TARGET" ]]
git -C "$TEST_DIR/remote.git" show "$BRANCH:$TARGET" |
  jq -e '.team=="links" and .cost_centre=="links" and .force_delete==false and .request_issue==70 and
    .github_repository=="golden-path-teambravo@363236741/ticket70-ecr-test@1000"' >/dev/null
echo "PASS: Two runs reused one ECR branch, PR and saved reference."

# A merged PR must still be reused, even after its branch is removed.
git -C "$TEST_DIR/seed" fetch --quiet "$TEST_DIR/remote.git" "$BRANCH"
git -C "$TEST_DIR/seed" merge --ff-only FETCH_HEAD
git -C "$TEST_DIR/seed" push --quiet "$TEST_DIR/remote.git" main
git -C "$TEST_DIR/remote.git" update-ref -d "refs/heads/$BRANCH"
jq '.state="MERGED"' "$MOCK_PR" > "$TEST_DIR/merged.json"
mv "$TEST_DIR/merged.json" "$MOCK_PR"
run_once
check_progress
if git -C "$TEST_DIR/remote.git" show-ref --verify --quiet "refs/heads/$BRANCH"; then
  echo "FAIL: Already merged ECR request was recreated." >&2
  exit 1
fi
echo "PASS: Merged ECR request reused without recreating its branch."

# Recorded PR missing: fail closed rather than create another PR.
rm "$MOCK_PR"
if run_once > "$TEST_DIR/missing.log" 2>&1; then
  echo "FAIL: Missing recorded ECR request was accepted." >&2
  exit 1
fi
grep -F 'Previously recorded ECR request is missing or does not match' "$TEST_DIR/missing.log"
[[ ! -e "$MOCK_PR" ]]
echo "PASS: Missing previously recorded ECR PR rejected."

# Simulate /retry after successful repository setup and failed ECR PR creation.
# Reuse the real progress tracker and ECR script from the workflow.
SERVICE=ticket71-ecr-retry
BRANCH="feat/ecr-request-$SERVICE"
export MOCK_PR="$TEST_DIR/recovery-pr.json"
export MOCK_PROGRESS="$TEST_DIR/recovery-progress.json"
export MOCK_PROGRESS_WRITES="$TEST_DIR/recovery-writes"
REPO_URL="https://github.com/golden-path-teambravo/$SERVICE"
(
  cd "$ROOT"
  python3 -m scripts.provisioning.request_progress record 70 repository_created "$REPO_URL"
)
export MOCK_FAIL_PR=true
if run_once > "$TEST_DIR/failure.log" 2>&1; then
  echo "FAIL: Deliberate PR creation failure was not propagated." >&2
  exit 1
fi
grep -F 'Simulated ECR PR creation failure' "$TEST_DIR/failure.log"
(
  cd "$ROOT"
  python3 -m scripts.provisioning.request_progress read 70
) | jq -e --arg repo "$REPO_URL" '
  .steps.repository_created.reference == $repo and
  .steps.ecr_request_created.status == "pending"
' >/dev/null
[[ ! -e "$MOCK_PR" ]]
FAILED_SHA=$(git -C "$TEST_DIR/remote.git" rev-parse "refs/heads/$BRANCH")

# Exercise the /retry authorisation CLI with an approved current issue.
cat > "$RUNNER_TEMP/current-issue.json" <<'EOF'
{"number":70,"state":"open","user":{"login":"developer"},"labels":[{"name":"approved"},{"name":"service-request"}],"body":"Synthetic request"}
EOF
cat > "$RUNNER_TEMP/retry-event.json" <<'EOF'
{"repository":{"full_name":"golden-path-teambravo/golden-path"},"action":"created","issue":{"number":70,"user":{"login":"developer"},"body":"Synthetic request"},"sender":{"login":"reviewer"},"comment":{"user":{"login":"reviewer"},"body":"/retry"}}
EOF
(
  cd "$ROOT"
  ISSUE=70 APPROVERS=reviewer GITHUB_EVENT_NAME=issue_comment \
    GITHUB_EVENT_PATH="$RUNNER_TEMP/retry-event.json" \
    GITHUB_OUTPUT="$RUNNER_TEMP/retry-auth-output" \
    python3 -m scripts.provisioning.request_retry
)
grep -Fx 'requester=developer' "$RUNNER_TEMP/retry-auth-output"

# The next authorised invocation runs the same idempotent setup step.
export MOCK_FAIL_PR=false
run_once
RECOVERED_SHA=$(git -C "$TEST_DIR/remote.git" rev-parse "refs/heads/$BRANCH")
[[ "$FAILED_SHA" == "$RECOVERED_SHA" ]]
(
  cd "$ROOT"
  python3 -m scripts.provisioning.request_progress read 70
) | jq -e --arg repo "$REPO_URL" --arg pr "$EXPECTED_PR_URL" '
  .steps.repository_created.reference == $repo and
  .steps.ecr_request_created.reference == $pr and
  .steps.ecr_request_created.status == "succeeded"
' >/dev/null
[[ "$(cat "$MOCK_PROGRESS_WRITES")" == "$(printf 'POST\nPATCH')" ]]
echo "PASS: Failed ECR step resumed; completed repository progress and original ECR branch preserved."
