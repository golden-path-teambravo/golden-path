#!/usr/bin/env bash
# Propose, but never merge or apply, an approved service's AWS infrastructure.
#
# Opens or reuses one pull request that adds
# terraform/resources/services/<service>.json. The manifest always gives the
# service its ECR repository and publishing role, plus any requested SQS queue
# or S3 bucket. Every check fails closed: the script stops on the first problem
# and records progress only after the pull request and its manifest have been
# verified.
#
# Usage: propose_resource_request.sh ISSUE CONFIG_FILE REPOSITORY
#
# CONFIG_FILE is the normalised configuration printed by service_request.py.
# REPOSITORY is the service repository in the immutable OIDC format
# golden-path-teambravo@<org id>/<service>@<repository id>; only it may publish
# the service's images.
# PR_TOKEN must be the linkly-platform-requests App's installation token for
# golden-path: Git and pull request operations use it, so the pull request
# triggers the Terraform plan. GH_TOKEN must be the workflow token: progress is
# written with it, because request_progress.py trusts only github-actions[bot].
# $GITHUB_WORKSPACE/resource-platform must be a checkout of golden-path.

set -euo pipefail

if [[ $# -ne 3 ]]; then
  echo "Usage: propose_resource_request.sh ISSUE CONFIG_FILE REPOSITORY" >&2
  exit 2
fi

ISSUE=$1
CONFIG=$2
REPOSITORY=$3

if [[ ! "$ISSUE" =~ ^[1-9][0-9]{0,9}$ ]]; then
  echo "::error::Invalid request issue." >&2
  exit 1
fi

PROGRESS_TOKEN="${GH_TOKEN:?GH_TOKEN must hold the workflow token}"
export GH_TOKEN="${PR_TOKEN:?PR_TOKEN must hold the platform App installation token}"

ROOT="${GITHUB_WORKSPACE:?}"
WORKTREE="$ROOT/resource-platform"
REPO="golden-path-teambravo/golden-path"
CONFIG=$(realpath -e -- "$CONFIG")
EXPECTED_DIR=$(mktemp -d "${RUNNER_TEMP:?}/resource-expected.XXXXXX")
trap 'rm -rf -- "$EXPECTED_DIR"' EXIT

generate() {
  (
    cd "$ROOT"
    python3 -m scripts.provisioning.resource_request \
      --config "$CONFIG" --issue "$ISSUE" --repository "$REPOSITORY" --directory "$1"
  )
}

progress() {
  (
    cd "$ROOT"
    GH_TOKEN="$PROGRESS_TOKEN" python3 -m scripts.provisioning.request_progress "$@"
  )
}

fail() {
  echo "::error::$1" >&2
  exit 1
}

# Validate the request and produce the expected manifest before touching Git.
generate "$EXPECTED_DIR"

shopt -s nullglob
generated=("$EXPECTED_DIR"/*.json)
shopt -u nullglob

[[ ${#generated[@]} -eq 1 ]] || fail "Expected exactly one generated manifest."

EXPECTED=${generated[0]}
SERVICE=$(basename "$EXPECTED" .json)
BRANCH="feat/resource-request-${SERVICE}"
TARGET="terraform/resources/services/${SERVICE}.json"
MARKER="Service request: $REPO#$ISSUE."
TITLE="feat(resources): set up AWS infrastructure for ${SERVICE}"

cd "$WORKTREE"

gh auth setup-git
git fetch origin --prune

SAVED_PR=$(progress read "$ISSUE" |
  jq -r '.steps.resource_request_created.reference // empty')

PULLS=$(gh pr list \
  --repo "$REPO" --head "$BRANCH" --base main --state all \
  --json url,state,body,isCrossRepository)

PR_COUNT=$(jq 'length' <<< "$PULLS")
[[ "$PR_COUNT" =~ ^[01]$ ]] ||
  fail "More than one resource PR uses $BRANCH; resolve them manually."

EXISTING=$(jq -c '.[0] // empty' <<< "$PULLS")
PR_URL=$(jq -r '.url // empty' <<< "$EXISTING")
PR_STATE=$(jq -r '.state // empty' <<< "$EXISTING")

if [[ -n "$SAVED_PR" && "$SAVED_PR" != "$PR_URL" ]]; then
  fail "Previously recorded resource PR is missing or does not match."
fi

if [[ -n "$PR_URL" ]]; then
  [[ $(jq -r '.isCrossRepository' <<< "$EXISTING") == "false" ]] ||
    fail "Existing resource PR does not come from this repository."

  PR_BODY=$(jq -r '.body // ""' <<< "$EXISTING")
  # The body must name this request, and only this request.
  if [[ "$PR_BODY" != *"$MARKER"* ]] ||
    [[ $(grep -o 'Service request: ' <<< "$PR_BODY" | wc -l) -ne 1 ]]; then
    fail "Existing resource PR belongs to a different request."
  fi
fi

# Check that a pull request carries exactly the expected manifest at a given
# commit before anything is recorded.
verify_pr() {
  local url=$1 state=$2 head=$3 details

  details=$(gh pr view "$url" --repo "$REPO" \
    --json url,state,body,headRefName,headRefOid,baseRefName,isCrossRepository,files)

  jq -e \
    --arg url "$url" --arg state "$state" --arg branch "$BRANCH" \
    --arg head "$head" --arg target "$TARGET" --arg marker "$MARKER" '
      .url == $url and
      .state == $state and
      .headRefName == $branch and
      .baseRefName == "main" and
      .isCrossRepository == false and
      ($head == "" or .headRefOid == $head) and
      ([.files[].path] == [$target]) and
      (.body | contains($marker))
    ' <<< "$details" > /dev/null ||
    fail "Resource PR $url does not match the expected request."

  jq -r '.headRefOid' <<< "$details"
}

if [[ "$PR_STATE" == "MERGED" ]]; then
  verify_pr "$PR_URL" MERGED "" > /dev/null
  git show "origin/main:$TARGET" | cmp -s "$EXPECTED" - ||
    fail "Merged resource manifest on main does not match this request."
  progress record "$ISSUE" resource_request_created "$PR_URL"
  echo "Reusing merged resource request: $PR_URL"
  exit 0
fi

if [[ "$PR_STATE" == "CLOSED" ]]; then
  fail "The previous resource PR was closed without merging."
fi

if [[ -n "$PR_STATE" && "$PR_STATE" != "OPEN" ]]; then
  fail "Unexpected resource PR state."
fi

if git cat-file -e "origin/main:$TARGET" 2>/dev/null; then
  fail "A resource manifest for $SERVICE already exists on main without a matching PR."
fi

# The remote branch's commit when checked; the push below succeeds only if the
# branch still has this value, so a concurrent change makes it fail.
if git show-ref --verify --quiet "refs/remotes/origin/$BRANCH"; then
  LEASE=$(git rev-parse "refs/remotes/origin/$BRANCH")

  # An existing branch may only add this request's manifest.
  [[ "$(git diff --name-only "origin/main...$LEASE")" == "$TARGET" ]] ||
    fail "Resource branch $BRANCH contains unexpected changes."
  git show "$LEASE:$TARGET" | cmp -s "$EXPECTED" - ||
    fail "Resource branch $BRANCH holds a manifest for a different request."

  git switch --quiet -c "$BRANCH" "$LEASE"
  git -c user.name="Linkly Resource Automation" \
    -c user.email="linkly-resources@users.noreply.github.com" \
    merge --quiet --no-edit origin/main
else
  if [[ "$PR_STATE" == "OPEN" ]]; then
    fail "Open resource PR has no accessible branch."
  fi
  LEASE=""
  git switch --quiet -c "$BRANCH" origin/main
fi

mkdir -p terraform/resources/services
generate "$WORKTREE/terraform/resources/services"
cmp -s "$EXPECTED" "$TARGET" || fail "Generated manifest does not match."

git add -- "$TARGET"

# Only this service's manifest may differ from main.
[[ "$(git diff --cached --name-only origin/main)" == "$TARGET" ]] ||
  fail "The resource branch would change more than $TARGET."
git diff --cached --check origin/main

if ! git diff --cached --quiet; then
  git -c user.name="Linkly Resource Automation" \
    -c user.email="linkly-resources@users.noreply.github.com" \
    commit --quiet -m "$TITLE"
fi

HEAD_SHA=$(git rev-parse HEAD)

# Never discard history: the new commit must build on what was checked.
if [[ -n "$LEASE" ]]; then
  git merge-base --is-ancestor "$LEASE" "$HEAD_SHA" ||
    fail "Resource branch update would discard commits."
fi

# Compare-and-swap: the update is refused if the remote branch is no longer at
# the checked commit (or, for a new branch, if it now exists).
git push --quiet --force-with-lease="refs/heads/$BRANCH:$LEASE" \
  origin "$HEAD_SHA:refs/heads/$BRANCH"

[[ "$(git ls-remote origin "refs/heads/$BRANCH" | cut -f1)" == "$HEAD_SHA" ]] ||
  fail "Remote branch $BRANCH does not hold the pushed commit."

# main may have changed since the first check.
git fetch --quiet origin main
if git cat-file -e "origin/main:$TARGET" 2>/dev/null; then
  fail "A resource manifest for $SERVICE appeared on main during this run."
fi

if [[ "$PR_STATE" == "OPEN" ]]; then
  echo "Reusing existing resource PR: $PR_URL"
else
  PR_URL=$(gh pr create --repo "$REPO" --base main --head "$BRANCH" \
    --title "$TITLE" \
    --body "Sets up the AWS infrastructure for ${SERVICE} recorded in \`${TARGET}\`: its ECR repository and image publishing role, plus any requested SQS queue or S3 bucket. $MARKER

Review the Terraform plan on this PR. After merge, terraform-resources.yml applies the change only once an independent reviewer has approved the final commit. A queue or bucket also creates Pod Identity associations, which need the EKS cluster: merge those only during an agreed testing window when EKS is running.")
fi

[[ "$PR_URL" =~ ^https://github\.com/golden-path-teambravo/golden-path/pull/[1-9][0-9]*$ ]] ||
  fail "Unexpected pull request URL."

verify_pr "$PR_URL" OPEN "$HEAD_SHA" > /dev/null
git show "$HEAD_SHA:$TARGET" | cmp -s "$EXPECTED" - ||
  fail "Pushed manifest does not match."

progress record "$ISSUE" resource_request_created "$PR_URL"
echo "Resource request PR: $PR_URL"
