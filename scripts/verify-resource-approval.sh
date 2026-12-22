#!/usr/bin/env bash
# Verify a merged resource change was approved on its final commit by an agreed approver
# who is not its author, a commit author or the service requester. Used by terraform-resources.yml.
set -euo pipefail

if [[ -z "${APPROVER_LIST:-}" ]]; then
  echo "::error::No approvers are configured (SERVICE_REQUEST_APPROVERS). Nothing applied."
  exit 1
fi

PR_JSON=$(gh api "repos/$GITHUB_REPOSITORY/commits/$GITHUB_SHA/pulls" |
  jq -c --arg sha "$GITHUB_SHA" '
    [.[] | select(.merged_at != null and .merge_commit_sha == $sha and .base.ref == "main")]
    | first // empty')

if [[ -z "$PR_JSON" ]]; then
  echo "::error::No merged pull request found for this commit. Direct pushes are not applied."
  exit 1
fi

PR_NUMBER=$(jq -r '.number' <<< "$PR_JSON")
AUTHOR=$(jq -r '.user.login' <<< "$PR_JSON")
HEAD_SHA=$(jq -r '.head.sha' <<< "$PR_JSON")

# The PR author and everyone who wrote or committed its commits cannot approve it.
EXCLUDED=$(gh api --paginate "repos/$GITHUB_REPOSITORY/pulls/$PR_NUMBER/commits" |
  jq -rs --arg author "$AUTHOR" '
    [$author] + [add[] | .author.login?, .committer.login?]
    | map(select(. != null)) | unique | join(",")')

# Stop if GitHub can't list the PR's files: otherwise a requester might not be excluded.
if ! FILES=$(gh api --paginate "repos/$GITHUB_REPOSITORY/pulls/$PR_NUMBER/files" --jq '.[].filename'); then
  echo "::error::Could not read the files changed in PR #$PR_NUMBER. Nothing applied."
  exit 1
fi

# For a service's resource manifest, the person who requested the service cannot
# approve it. The issue number comes from the merged manifest, the requester from the API.
while IFS= read -r manifest; do
  [[ "$manifest" =~ ^terraform/resources/services/[^/]+\.json$ ]] || continue
  git cat-file -e "$GITHUB_SHA:$manifest" 2>/dev/null || continue
  ISSUE=$(git show "$GITHUB_SHA:$manifest" | jq -er '.request_issue | numbers')
  REQUESTER=$(gh api "repos/$GITHUB_REPOSITORY/issues/$ISSUE" --jq '.user.login')
  EXCLUDED="$EXCLUDED,$REQUESTER"
  echo "$manifest belongs to request #$ISSUE by $REQUESTER."
done <<< "$FILES"

APPROVERS=$(gh api --paginate "repos/$GITHUB_REPOSITORY/pulls/$PR_NUMBER/reviews" |
  jq -rs --arg excluded "$EXCLUDED" --arg allowed "$APPROVER_LIST" --arg head "$HEAD_SHA" '
    ($excluded | ascii_downcase | split(",")) as $excluded
    | ($allowed | ascii_downcase | [splits("[,\\s]+")] | map(select(. != ""))) as $allowed
    | add
    | map(select(.state == "APPROVED" or .state == "CHANGES_REQUESTED" or .state == "DISMISSED"))
    | group_by(.user.login)
    | map(max_by(.submitted_at))
    | map(select(.state == "APPROVED" and .commit_id == $head))
    | map(.user.login)
    | map(select((ascii_downcase | IN($allowed[])) and (ascii_downcase | IN($excluded[]) | not)))
    | join(", ")')

if [[ -z "$APPROVERS" ]]; then
  echo "::error::PR #$PR_NUMBER has no approval on its final commit from an agreed approver who is not its author, a commit author or the service requester ($EXCLUDED). Nothing applied."
  exit 1
fi

echo "PR #$PR_NUMBER approved on its final commit by: $APPROVERS (excluded: $EXCLUDED)"
