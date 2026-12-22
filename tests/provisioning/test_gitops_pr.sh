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

export IMAGE_REPOSITORY="123456789012.dkr.ecr.eu-west-2.amazonaws.com/linkly/ticket68-pr-test"
export IMAGE_DIGEST="sha256:$(printf 'a%.0s' {1..64})"

export MOCK_PR="$TEST_DIR/mock-pr.json"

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

    echo '{"url":"https://example.invalid/pull/1","state":"OPEN"}' \
      > "$MOCK_PR"

    echo "https://example.invalid/pull/1"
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
  "$TEST_DIR/propose.sh" <<'PY'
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
  )
}

# First run: create branch and PR.
export GITHUB_OUTPUT="$TEST_DIR/first-output"

run_workflow

FIRST_SHA=$(git -C "$TEST_DIR/remote.git" \
  rev-parse "refs/heads/$BRANCH")

mv "$GITHUB_WORKSPACE/gitops" "$TEST_DIR/first-checkout"

# Second run: reuse the existing branch and PR.
export GITHUB_OUTPUT="$TEST_DIR/second-output"

run_workflow

SECOND_SHA=$(git -C "$TEST_DIR/remote.git" \
  rev-parse "refs/heads/$BRANCH")

# The branch commit and PR URL must remain unchanged.
[[ "$FIRST_SHA" == "$SECOND_SHA" ]]

grep -Fx "pr_url=https://example.invalid/pull/1" \
  "$TEST_DIR/first-output"

grep -Fx "pr_url=https://example.invalid/pull/1" \
  "$TEST_DIR/second-output"

echo "PASS: Repeated runs reused the same branch and pull request."
# Regression: reject conflicting Helm resource names.
echo "Testing Helm resource name collision..."

mv "$GITHUB_WORKSPACE/gitops" "$TEST_DIR/second-checkout"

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

if git -C "$TEST_DIR/remote.git" show-ref --verify --quiet "refs/heads/feat/initial-values-links-web-service"; then
  echo "FAIL: Conflicting branch was pushed."
  exit 1
fi

echo "PASS: Resource collision rejected before branch push or PR creation."
