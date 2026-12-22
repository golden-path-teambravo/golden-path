# Malformed JSON stops the plan in jsondecode, before any precondition, so it
# cannot be expressed with expect_failures. This run is expected to FAIL and is
# kept out of the default tests/ directory. check_malformed.sh runs it and
# passes only if Terraform reports the JSON error.

mock_provider "aws" {}

override_data {
  target = data.aws_caller_identity.current
  values = { account_id = "264724983119" }
}

run "malformed_json_fails_the_plan" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/malformed/truncated-json"
  }
}
