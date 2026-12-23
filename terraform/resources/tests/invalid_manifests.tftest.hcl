# Every invalid manifest must fail the plan, not be skipped or coerced.
# Each run plans one fixture directory from tests/fixtures/invalid and expects
# the manifest validation precondition to fail.
# Malformed JSON fails earlier, in jsondecode, and is tested by
# tests/malformed/check_malformed.sh.

mock_provider "aws" {
  # Policy documents are checked with the real provider in
  # service_access_policies.tftest.hcl; here they only need to be valid JSON.
  mock_data "aws_iam_policy_document" {
    defaults = {
      json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
    }
  }
}

override_data {
  target = data.aws_caller_identity.current
  values = { account_id = "264724983119" }
}

run "rejects_bucket_name_39" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/bucket-name-39"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_bucket_name_40" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/bucket-name-40"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_duplicate_environment" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/duplicate-environment"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_duplicate_key" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/duplicate-key"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_fractional_issue" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/fractional-issue"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_invalid_environment" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/invalid-environment"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_invalid_name_double_hyphen" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/invalid-name-double-hyphen"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_invalid_name_long" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/invalid-name-long"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_invalid_name_short" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/invalid-name-short"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_invalid_name_trailing_hyphen" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/invalid-name-trailing-hyphen"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_invalid_name_uppercase" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/invalid-name-uppercase"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_invalid_team" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/invalid-team"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_missing_field" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/missing-field"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_nested_file" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/nested-file"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_not_an_object" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/not-an-object"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_null_value" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/null-value"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_reserved_access_test" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/reserved-access-test"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_reserved_golden_path" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/reserved-golden-path"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_reserved_hello_worker" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/reserved-hello-worker"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_reserved_prefix" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/reserved-prefix"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_service_account_conflict" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/service-account-conflict"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_service_account_reserved" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/service-account-reserved"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_string_boolean" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/string-boolean"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_string_environment" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/string-environment"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_string_issue" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/string-issue"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_unexpected_file" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/unexpected-file"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_unknown_field" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/unknown-field"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_unordered_environments" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/unordered-environments"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_uppercase_team" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/uppercase-team"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_zero_issue" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/zero-issue"
  }

  expect_failures = [data.aws_partition.service_manifests]
}


run "rejects_wrong_repository" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/wrong-repository"
  }

  expect_failures = [data.aws_partition.service_manifests]
}

run "rejects_wrong_organisation" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/invalid/wrong-organisation"
  }

  expect_failures = [data.aws_partition.service_manifests]
}
