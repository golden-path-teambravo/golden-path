#!/usr/bin/env bash
set -euo pipefail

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

if [[ "$GITHUB_RUN_NUMBER" != "$LATEST_RUN" ]]; then
  echo "::error::A newer workflow run exists or freshness could not be verified"
  exit 1
fi

echo "Build freshness verified"