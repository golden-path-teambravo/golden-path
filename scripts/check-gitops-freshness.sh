#!/usr/bin/env bash
set -euo pipefail

# Fail closed unless this invocation explicitly proves it is current. The caller
# uses this output to gate the GitOps write step; a superseded run is a no-op.
: "${GITHUB_OUTPUT:?GITHUB_OUTPUT is required}"
echo "fresh=false" >> "$GITHUB_OUTPUT"

# Reject builds from an outdated source commit.
MAIN_SHA=$(gh api \
  "repos/${GITHUB_REPOSITORY}/git/ref/heads/main" \
  --jq '.object.sha')

if [[ "$GITHUB_SHA" != "$MAIN_SHA" ]]; then
  echo "::error::Source commit is no longer current on main"
  exit 1
fi

# Identify the calling workflow.
WORKFLOW_ID=$(gh api \
  "repos/${GITHUB_REPOSITORY}/actions/runs/${GITHUB_RUN_ID}" \
  --jq '.workflow_id')

[[ "$WORKFLOW_ID" =~ ^[0-9]+$ ]]

# Find the newest run of this workflow for the current source commit.
LATEST_RUN=$(gh api --paginate \
  "repos/${GITHUB_REPOSITORY}/actions/workflows/${WORKFLOW_ID}/runs?branch=main&head_sha=${GITHUB_SHA}&per_page=100" \
  --jq '.workflow_runs[].run_number' |
  jq -es 'max // 0')

[[ "$GITHUB_RUN_NUMBER" =~ ^[0-9]+$ && "$LATEST_RUN" =~ ^[0-9]+$ ]]

if (( GITHUB_RUN_NUMBER < LATEST_RUN )); then
  echo "::notice::A newer sync run exists; skipping this run's GitOps update"
  exit 0
fi

if [[ "$GITHUB_RUN_NUMBER" != "$LATEST_RUN" ]]; then
  echo "::error::Build freshness could not be verified"
  exit 1
fi

echo "fresh=true" >> "$GITHUB_OUTPUT"
echo "Build freshness verified"
