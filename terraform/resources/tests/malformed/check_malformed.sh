#!/usr/bin/env bash
# Pass only if a malformed manifest makes the Terraform plan fail.
# Run from terraform/resources after terraform init -backend=false.

set -uo pipefail

output=$(terraform test -no-color -test-directory=tests/malformed 2>&1)
status=$?

if [[ $status -eq 0 ]]; then
  echo "FAIL: a malformed manifest did not fail the plan" >&2
  exit 1
fi

if ! grep -q 'Call to function "jsondecode" failed' <<< "$output"; then
  echo "FAIL: the plan failed for an unexpected reason:" >&2
  echo "$output" >&2
  exit 1
fi

echo "PASS: malformed manifest fails the plan (terraform test exit $status)"
