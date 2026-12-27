#!/usr/bin/env bash
# Refuse a creation token stripped of repository permissions after all selected
# repositories have been deleted. Never print tokens or API response bodies.
set -euo pipefail
: "${GH_TOKEN:?GH_TOKEN must be set}"
count=$(gh api /installation/repositories --jq '.total_count')
if [[ ! "$count" =~ ^[0-9]+$ ]] || [[ "$count" -eq 0 ]]; then
  echo '::error::The publisher App has no selected repositories. Select the permanent empty linkly-provisioning-anchor repository in its installation, then retry this request. Do not grant access to all repositories.' >&2
  exit 1
fi
printf 'Publisher installation has %s accessible repository/repositories.\n' "$count"
