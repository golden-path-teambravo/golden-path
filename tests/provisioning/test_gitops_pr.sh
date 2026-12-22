#!/usr/bin/env bash

set -euo pipefail

ROOT=$(git rev-parse --show-toplevel)

TEST_DIR=$(mktemp -d)
trap 'rm -rf "$TEST_DIR"' EXIT

export GITHUB_WORKSPACE="$TEST_DIR/workspace"
export RUNNER_TEMP="$TEST_DIR/runner"
export REAL_PYTHON="$(command -v python3)"

export GITOPS_REPO="golden-path-teambravo/golden-path-gitops"
export ISSUE_NUMBER=68
export PROGRESS_TOKEN="mock-platform-token"

export IMAGE_REPOSITORY="123456789012.dkr.ecr.eu-west-2.amazonaws.com/linkly/ticket68-pr-test"
export IMAGE_DIGEST="sha256:$(printf 'a%.0s' {1..64})"

export MOCK_PR="$TEST_DIR/mock-pr.json"
export EXPECTED_PR_URL="https://github.com/golden-path-teambravo/golden-path-gitops/pull/1"
export MOCK_PROGRESS="$TEST_DIR/mock-progress.json"
export MOCK_PROGRESS_WRITES="$TEST_DIR/mock-progress-writes.log"
export MOCK_PROGRESS_ENDPOINT="repos/golden-path-teambravo/golden-path/issues/$ISSUE_NUMBER/comments"

mkdir -p \
  "$GITHUB_WORKSPACE" \
  "$RUNNER_TEMP/gitops-venv/bin" \
  "$RUNNER_TEMP/expected-values" \
  "$TEST_DIR/bin" \
  "$TEST_DIR/seed"

ln -s "$ROOT/scripts" "$GITHUB_WORKSPACE/scripts"

# Use the current Python environment.
cat > "$RUNNER_TEMP/gitops-venv/bin/python" <<'EOF'
#!/usr/bin/env bash
exec "$REAL_PYTHON" "$@"
EOF

chmod +x "$RUNNER_TEMP/gitops-venv/bin/python"

# Mock GitHub CLI so no real GitHub requests are made.
cat > "$TEST_DIR/bin/gh" <<'EOF'
#!/usr/bin/env bash

set -euo pipefail

case "$1 $2" in
  "auth setup-git")
    ;;

  "pr list")
    if [[ -f "$MOCK_PR" ]]; then
      cat "$MOCK_PR"
    fi
    ;;

  "pr create")
    if [[ -f "$MOCK_PR" ]]; then
      echo "Duplicate PR creation attempted" >&2
      exit 1
    fi

    body=""
    while [[ $# -gt 0 ]]; do
      case "$1" in
        --body)
          body="$2"
          shift 2
          ;;
        *)
          shift
          ;;
      esac
    done

    jq -cn --arg url "$EXPECTED_PR_URL" --arg body "$body" \
      '{url: $url, state: "OPEN", body: $body}' > "$MOCK_PR"

    echo "$EXPECTED_PR_URL"
    ;;

  "api --method")
    case "$3" in
      GET)
        [[ "$4" == "$MOCK_PROGRESS_ENDPOINT?per_page=100&page=1" ]]
        if [[ -f "$MOCK_PROGRESS" ]]; then
          cat "$MOCK_PROGRESS"
        else
          echo '[]'
        fi
        ;;
      POST)
        [[ "$4" == "$MOCK_PROGRESS_ENDPOINT" ]]
        [[ ! -e "$MOCK_PROGRESS" ]]
        jq -ce '[{id: 1, user: {login: "github-actions[bot]"}, body: .body}]' \
          > "$MOCK_PROGRESS"
        jq '.[0]' "$MOCK_PROGRESS"
        echo POST >> "$MOCK_PROGRESS_WRITES"
        ;;
      *)
        echo "Unexpected progress API operation: $3" >&2
        exit 1
        ;;
    esac
    ;;

  *)
    echo "Unexpected GitHub command: $*" >&2
    exit 1
    ;;
esac
EOF

chmod +x "$TEST_DIR/bin/gh"
export PATH="$TEST_DIR/bin:$PATH"

# Create an isolated GitOps repository from main.
git -C "$HOME/golden-path-gitops" archive origin/main |
  tar -x -C "$TEST_DIR/seed"

git -C "$TEST_DIR/seed" init -q -b main
git -C "$TEST_DIR/seed" config user.name "GitOps Test"
git -C "$TEST_DIR/seed" config user.email "test@example.invalid"
git -C "$TEST_DIR/seed" config commit.gpgsign false

git -C "$TEST_DIR/seed" add .
git -C "$TEST_DIR/seed" commit -qm "test: initialise fixture"

git clone --quiet --bare \
  "$TEST_DIR/seed" "$TEST_DIR/remote.git"

# Extract the actual PR creation step from the workflow.
python3 - \
  "$ROOT/.github/workflows/reusable-gitops-values.yml" \
  "$TEST_DIR/propose.sh" \
  "$TEST_DIR/record-progress.sh" <<'PY'
import sys
from pathlib import Path

import yaml

workflow = yaml.safe_load(Path(sys.argv[1]).read_text())

step = next(
    item
    for item in workflow["jobs"]["propose"]["steps"]
    if item.get("id") == "propose"
)

Path(sys.argv[2]).write_text(step["run"])

record = next(
    item
    for item in workflow["jobs"]["propose"]["steps"]
    if item.get("name") == "Record GitOps Progress"
)
Path(sys.argv[3]).write_text(record["run"])
PY

cat > "$RUNNER_TEMP/service.json" <<'EOF'
{
  "service": "ticket68-pr-test",
  "team": "links",
  "type": "web",
  "environments": ["dev", "prod"],
  "size": "small"
}
EOF

python3 -m scripts.provisioning.gitops_values \
  --request "$RUNNER_TEMP/service.json" \
  --gitops-dir "$RUNNER_TEMP/expected-values" \
  --image-repository "$IMAGE_REPOSITORY" \
  --image-digest "$IMAGE_DIGEST"

BRANCH="feat/initial-values-links-ticket68-pr-test"

run_workflow() {
  git clone --quiet \
    "$TEST_DIR/remote.git" \
    "$GITHUB_WORKSPACE/gitops"

  git -C "$GITHUB_WORKSPACE/gitops" \
    config commit.gpgsign false

  (
    cd "$GITHUB_WORKSPACE/gitops"
    bash "$TEST_DIR/propose.sh"
  ) || return $?

  # The workflow only records progress after the proposal succeeds.
  local pr_url
  pr_url=$(sed -n 's/^pr_url=//p' "$GITHUB_OUTPUT")
  [[ -n "$pr_url" ]] || return 1

  (
    cd "$GITHUB_WORKSPACE"
    export PR_URL="$pr_url"
    bash "$TEST_DIR/record-progress.sh"
  )
}

check_progress() {
  python3 -m scripts.provisioning.request_progress read "$ISSUE_NUMBER" |
    jq -e --arg url "$EXPECTED_PR_URL" '
      .steps.gitops_pr_created.status == "succeeded" and
      .steps.gitops_pr_created.reference == $url
    ' >/dev/null

  # Exactly one comment creation and no unnecessary updates.
  [[ "$(cat "$MOCK_PROGRESS_WRITES")" == "POST" ]]
}

# First run: create branch and PR.
export GITHUB_OUTPUT="$TEST_DIR/first-output"

run_workflow
check_progress

FIRST_SHA=$(git -C "$TEST_DIR/remote.git" \
  rev-parse "refs/heads/$BRANCH")

mv "$GITHUB_WORKSPACE/gitops" "$TEST_DIR/first-checkout"

# Second run: reuse the existing branch and PR.
export GITHUB_OUTPUT="$TEST_DIR/second-output"

run_workflow
check_progress

SECOND_SHA=$(git -C "$TEST_DIR/remote.git" \
  rev-parse "refs/heads/$BRANCH")

# The branch commit and PR URL must remain unchanged.
[[ "$FIRST_SHA" == "$SECOND_SHA" ]]

grep -Fx "pr_url=$EXPECTED_PR_URL" \
  "$TEST_DIR/first-output"

grep -Fx "pr_url=$EXPECTED_PR_URL" \
  "$TEST_DIR/second-output"

echo "PASS: Repeated runs reused the same branch and pull request."
echo "PASS: Newly created and reused PRs preserved one progress record."

# Simulate an existing PR whose original progress write was interrupted.
mv "$GITHUB_WORKSPACE/gitops" "$TEST_DIR/second-checkout"
export MOCK_PROGRESS="$TEST_DIR/retry-progress.json"
export MOCK_PROGRESS_WRITES="$TEST_DIR/retry-progress-writes.log"
export GITHUB_OUTPUT="$TEST_DIR/retry-output"

run_workflow
check_progress

RETRY_SHA=$(git -C "$TEST_DIR/remote.git" rev-parse "refs/heads/$BRANCH")
[[ "$FIRST_SHA" == "$RETRY_SHA" ]]
grep -Fx "pr_url=$EXPECTED_PR_URL" "$GITHUB_OUTPUT"

echo "PASS: Reusing an existing PR recovered missing progress."

# Regression: reject conflicting Helm resource names.
echo "Testing Helm resource name collision..."

mv "$GITHUB_WORKSPACE/gitops" "$TEST_DIR/third-checkout"

cat > "$TEST_DIR/existing-web.json" <<'EOF'
{
  "service": "web",
  "team": "links",
  "type": "web",
  "environments": ["dev"],
  "size": "small"
}
EOF

python3 -m scripts.provisioning.gitops_values \
  --request "$TEST_DIR/existing-web.json" \
  --gitops-dir "$TEST_DIR/seed" \
  --image-repository "123456789012.dkr.ecr.eu-west-2.amazonaws.com/linkly/web" \
  --image-digest "$IMAGE_DIGEST"

git -C "$TEST_DIR/seed" add services/links/web

git -C "$TEST_DIR/seed" commit -qm \
  "test: register existing web service"

git -C "$TEST_DIR/seed" push --quiet \
  "$TEST_DIR/remote.git" main

cat > "$RUNNER_TEMP/service.json" <<'EOF'
{
  "service": "web-service",
  "team": "links",
  "type": "web",
  "environments": ["dev"],
  "size": "small"
}
EOF

export IMAGE_REPOSITORY="123456789012.dkr.ecr.eu-west-2.amazonaws.com/linkly/web-service"
export MOCK_PR="$TEST_DIR/collision-pr.json"
export MOCK_PROGRESS="$TEST_DIR/collision-progress.json"
export MOCK_PROGRESS_WRITES="$TEST_DIR/collision-progress-writes.log"
export GITHUB_OUTPUT="$TEST_DIR/collision-output"

python3 -m scripts.provisioning.gitops_values \
  --request "$RUNNER_TEMP/service.json" \
  --gitops-dir "$RUNNER_TEMP/expected-values" \
  --image-repository "$IMAGE_REPOSITORY" \
  --image-digest "$IMAGE_DIGEST"

if run_workflow > "$TEST_DIR/collision.log" 2>&1; then
  cat "$TEST_DIR/collision.log"
  echo "FAIL: Conflicting service resources were accepted."
  exit 1
fi

grep -F "ERROR [duplicate-resource]" "$TEST_DIR/collision.log"

[[ ! -e "$MOCK_PR" ]]
[[ ! -e "$MOCK_PROGRESS" ]]

if git -C "$TEST_DIR/remote.git" show-ref --verify --quiet "refs/heads/feat/initial-values-links-web-service"; then
  echo "FAIL: Conflicting branch was pushed."
  exit 1
fi

echo "PASS: Resource collision rejected before branch push or PR creation."

# A previously recorded PR must never be recreated if it becomes inaccessible.
mv "$GITHUB_WORKSPACE/gitops" "$TEST_DIR/collision-checkout"

cat > "$RUNNER_TEMP/service.json" <<'EOF'
{
  "service": "ticket68-pr-test",
  "team": "links",
  "type": "web",
  "environments": ["dev", "prod"],
  "size": "small"
}
EOF

export IMAGE_REPOSITORY="123456789012.dkr.ecr.eu-west-2.amazonaws.com/linkly/ticket68-pr-test"
export MOCK_PROGRESS="$TEST_DIR/mock-progress.json"
export MOCK_PROGRESS_WRITES="$TEST_DIR/mock-progress-writes.log"
export MOCK_PR="$TEST_DIR/missing-pr.json"
export GITHUB_OUTPUT="$TEST_DIR/missing-pr-output"

if run_workflow > "$TEST_DIR/missing-pr.log" 2>&1; then
  cat "$TEST_DIR/missing-pr.log"
  echo "FAIL: Missing recorded PR was not rejected."
  exit 1
fi

grep -F "Previously recorded GitOps PR is missing or does not match." "$TEST_DIR/missing-pr.log"
[[ ! -e "$MOCK_PR" ]]
echo "PASS: Missing previously recorded GitOps PR rejected."

# Do not reuse an open GitOps PR belonging to another service request.
mv "$GITHUB_WORKSPACE/gitops" "$TEST_DIR/missing-pr-checkout"
export MOCK_PROGRESS="$TEST_DIR/other-request-progress.json"
export MOCK_PROGRESS_WRITES="$TEST_DIR/other-request-writes.log"
export MOCK_PR="$TEST_DIR/other-request-pr.json"
export GITHUB_OUTPUT="$TEST_DIR/other-request-output"

jq -cn --arg url "$EXPECTED_PR_URL" \
  '{url: $url, state: "OPEN", body: "Service request: golden-path-teambravo/golden-path#999."}' > "$MOCK_PR"

if run_workflow > "$TEST_DIR/other-request.log" 2>&1; then
  cat "$TEST_DIR/other-request.log"
  echo "FAIL: PR belonging to another request was accepted."
  exit 1
fi

grep -F "Existing GitOps PR belongs to a different request." "$TEST_DIR/other-request.log"
[[ ! -e "$MOCK_PROGRESS" ]]
echo "PASS: GitOps PR belonging to another request rejected."
