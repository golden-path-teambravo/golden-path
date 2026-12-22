#!/usr/bin/env bash
# Propose, but never merge or apply, an approved service's ECR configuration.

set -euo pipefail

if [[ $# -ne 4 ]]; then
  echo "Usage: propose_ecr_request.sh ISSUE SERVICE TEAM REPOSITORY" >&2
  exit 2
fi

ISSUE=$1
SERVICE=$2
TEAM=$3
# The service repository allowed to publish, as owner@owner_id/repository@repository_id.
REPOSITORY=$4

# The PR is opened with the platform GitHub App's token (PR_TOKEN), so Terraform CI runs
# on it. Progress is still written with the workflow token, the only author request_progress trusts.
PROGRESS_TOKEN="${GH_TOKEN:?}"
export GH_TOKEN="${PR_TOKEN:?}"

ROOT="${GITHUB_WORKSPACE:?}"
WORKTREE="$ROOT/ecr-platform"
REPO="golden-path-teambravo/golden-path"
EXPECTED_DIR=$(mktemp -d "${RUNNER_TEMP:?}/ecr-expected.XXXXXX")
trap 'rm -rf "$EXPECTED_DIR"' EXIT

generate() {
  (
    cd "$ROOT"
    python3 -m scripts.provisioning.ecr_request \
      --directory "$1" --service "$SERVICE" --team "$TEAM" --issue "$ISSUE" \
      --repository "$REPOSITORY"
  )
}

progress() {
  (
    cd "$ROOT"
    GH_TOKEN="$PROGRESS_TOKEN" python3 -m scripts.provisioning.request_progress "$@"
  )
}

# Validate inputs and produce the expected file before using them in a branch.
generate "$EXPECTED_DIR"

BRANCH="feat/ecr-request-${SERVICE}"
TARGET="terraform/foundation/ecr-services/${SERVICE}.json"
MARKER="Service request: $REPO#$ISSUE."
EXPECTED="$EXPECTED_DIR/$SERVICE.json"

cd "$WORKTREE"

gh auth setup-git
git config user.name "Linkly ECR Automation"
git config user.email "linkly-ecr@users.noreply.github.com"
git fetch origin --prune

SAVED_PR=$(progress read "$ISSUE" |
  jq -r '.steps.ecr_request_created.reference // empty')

EXISTING_PR=$(gh pr list \
  --repo "$REPO" --head "$BRANCH" --base main --state all \
  --json url,state,body --jq '.[0] // empty')

PR_URL=$(jq -r '.url // empty' <<< "$EXISTING_PR")
PR_STATE=$(jq -r '.state // empty' <<< "$EXISTING_PR")

if [[ -n "$SAVED_PR" && "$SAVED_PR" != "$PR_URL" ]]; then
  echo "::error::Previously recorded ECR request is missing or does not match."
  exit 1
fi

if [[ -n "$PR_URL" ]]; then
  PR_BODY=$(jq -r '.body // ""' <<< "$EXISTING_PR")
  if [[ "$PR_BODY" != *"$MARKER"* ]]; then
    echo "::error::Existing ECR PR belongs to a different request."
    exit 1
  fi
fi

if [[ "$PR_STATE" == "MERGED" ]]; then
  git show "origin/main:$TARGET" | cmp "$EXPECTED" -
  progress record "$ISSUE" ecr_request_created "$PR_URL"
  echo "Reusing merged ECR request: $PR_URL"
  exit 0
fi

if [[ "$PR_STATE" == "CLOSED" ]]; then
  echo "::error::The previous ECR request was closed."
  exit 1
fi

if git cat-file -e "origin/main:$TARGET" 2>/dev/null; then
  echo "::error::ECR configuration already exists on main."
  exit 1
fi

if git show-ref --verify --quiet "refs/remotes/origin/$BRANCH"; then
  git switch -c "$BRANCH" --track "origin/$BRANCH"
  git merge --no-edit origin/main
else
  if [[ "$PR_STATE" == "OPEN" ]]; then
    echo "::error::Open ECR PR has no accessible branch."
    exit 1
  fi
  git switch -c "$BRANCH" origin/main
fi

generate "$WORKTREE/terraform/foundation/ecr-services"
cmp "$EXPECTED" "$TARGET"

git add -- "$TARGET"

# Only this service's manifest may be changed.
[[ "$(git diff --name-only origin/main)" == "$TARGET" ]]
git diff --check origin/main

if ! git diff --cached --quiet; then
  git commit -m "feat(ecr): register ${SERVICE}"
fi

git push origin "HEAD:refs/heads/$BRANCH"

if [[ "$PR_STATE" == "OPEN" ]]; then
  echo "Reusing existing ECR PR: $PR_URL"
else
  PR_URL=$(gh pr create --repo "$REPO" --base main --head "$BRANCH" \
    --title "feat(ecr): register ${SERVICE}" \
    --body "Requests scoped ECR repository and publishing role for ${SERVICE} (${TEAM}). $MARKER Review the Terraform plan before applying; the protected GitHub environment ecr-${SERVICE} must be configured before publishing.")
fi

progress record "$ISSUE" ecr_request_created "$PR_URL"
echo "ECR request PR: $PR_URL"
