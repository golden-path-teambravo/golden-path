# Offline checks for manifest loading, validation and naming.
# The AWS provider is mocked, so no AWS API is called and nothing is created;
# runs that use apply only evaluate the configuration against mocked values,
# which gives every mocked ARN a distinct random value.
# Run from terraform/resources:
#   terraform init -backend=false && terraform test

mock_provider "aws" {
  # Policy documents are checked with the real provider in
  # service_access_policies.tftest.hcl; here they only need to be valid JSON.
  mock_data "aws_iam_policy_document" {
    defaults = {
      json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
    }
  }

  # The Pod Identity association validates the role ARN format.
  mock_resource "aws_iam_role" {
    defaults = {
      arn = "arn:aws:iam::264724983119:role/mock-service-role"
    }
  }
}

override_data {
  target = data.aws_caller_identity.current
  values = { account_id = "264724983119" }
}

variables {
  enable_access_test_resources = true
}

run "access_tests_disabled_by_default" {
  command = plan

  variables {
    enable_access_test_resources = false
    service_manifest_dir         = "tests/fixtures/empty"
  }

  assert {
    condition     = length(module.access_test_queue) == 0 && length(module.access_test_bucket) == 0 && length(module.access_test_access) == 0
    error_message = "Disabled access tests must not create queues, a bucket or Pod Identity roles."
  }
}

# An empty directory adds nothing and leaves explicitly enabled access-test resources unchanged.
run "empty_directory_adds_nothing" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/empty"
  }

  assert {
    condition     = length(local.service_manifests) == 0 && length(local.service_envs) == 0
    error_message = "An empty directory must not produce any service."
  }

  assert {
    condition     = length(module.service_queue) == 0 && length(module.service_bucket) == 0 && length(module.service_access) == 0
    error_message = "An empty directory must not add any module instance."
  }

  assert {
    condition     = toset(keys(module.access_test_queue)) == toset(["dev", "prod"]) && toset(keys(module.access_test_access)) == toset(["dev", "prod"])
    error_message = "access-test must keep its dev and prod instances."
  }
}

# The real services/ directory must load and validate too.
run "repository_manifests_are_valid" {
  command = plan

  assert {
    condition     = length(local.invalid_manifests) == 0 && length(local.unexpected_manifest_files) == 0
    error_message = "Manifests in services/ must be valid."
  }
}

run "queue_bucket_and_combined_requests" {
  command = apply

  variables {
    service_manifest_dir = "tests/fixtures/examples"
  }

  # Each environment of each service is planned separately.
  assert {
    condition = toset(keys(local.service_envs)) == toset([
      "billing-service/dev", "billing-service/prod", "orders/dev", "reports/dev", "reports/prod",
    ])
    error_message = "Unexpected service environments: ${jsonencode(keys(local.service_envs))}."
  }

  assert {
    condition     = toset(keys(module.service_queue)) == toset(["billing-service/dev", "billing-service/prod", "orders/dev"])
    error_message = "Queues must exist only where requested."
  }

  assert {
    condition     = toset(keys(module.service_bucket)) == toset(["billing-service/dev", "billing-service/prod", "reports/dev", "reports/prod"])
    error_message = "Buckets must exist only where requested."
  }

  assert {
    condition     = toset(keys(module.service_access)) == toset(keys(local.service_envs))
    error_message = "Every service environment needs its own role."
  }

  assert {
    condition     = !contains(keys(local.service_envs), "orders/prod")
    error_message = "A dev-only request must not create prod resources."
  }

  assert {
    condition = alltrue([
      local.service_envs["orders/dev"].namespace == "links-dev",
      local.service_envs["reports/prod"].namespace == "analytics-prod",
      local.service_envs["billing-service/dev"].namespace == "accounts-dev",
    ])
    error_message = "Namespaces must be <team>-<environment>."
  }

  # The shared chart uses the release name when it already contains "service".
  assert {
    condition = alltrue([
      local.service_envs["orders/dev"].service_account == "orders-service",
      local.service_envs["reports/dev"].service_account == "reports-service",
      local.service_envs["billing-service/dev"].service_account == "billing-service",
    ])
    error_message = "Service accounts must match the names the shared Helm chart renders."
  }

  assert {
    condition = alltrue([
      local.service_envs["orders/dev"].queue_name == "linkly-orders-dev",
      local.service_envs["billing-service/prod"].queue_name == "linkly-billing-service-prod",
      local.service_envs["reports/prod"].bucket_name == "linkly-reports-prod-264724983119",
      local.service_envs["billing-service/dev"].bucket_name == "linkly-billing-service-dev-264724983119",
    ])
    error_message = "Queue and bucket names must follow the documented convention."
  }

  assert {
    condition = alltrue([
      for key, access in module.service_access : access.role_name == local.service_envs[key].role_name
    ]) && module.service_access["orders/dev"].role_name == "linkly-svc-orders-dev"
    error_message = "Role names must be linkly-svc-<service>-<environment>."
  }

  # Each role gets exactly its own environment's main queue and bucket.
  assert {
    condition = alltrue([
      for key, env in local.service_envs :
      local.service_access_resources[key].queue_arns == (env.queue ? [module.service_queue[key].queue_arn] : []) &&
      local.service_access_resources[key].bucket_arns == (env.bucket ? [module.service_bucket[key].bucket_arn] : [])
    ])
    error_message = "A role must receive only its own environment's queue and bucket."
  }

  # No role receives a dead-letter queue.
  assert {
    condition = alltrue(flatten([
      for key, access in local.service_access_resources : [
        for queue_key, queue in module.service_queue : !contains(access.queue_arns, queue.dlq_arn)
      ]
    ]))
    error_message = "No role may receive a dead-letter queue."
  }

  # No role receives another service's or environment's resources.
  assert {
    condition = alltrue(flatten([
      for key, access in local.service_access_resources : concat(
        [for other, queue in module.service_queue : !contains(access.queue_arns, queue.queue_arn) if other != key],
        [for other, bucket in module.service_bucket : !contains(access.bucket_arns, bucket.bucket_arn) if other != key],
      )
    ]))
    error_message = "A role must not receive another service's or environment's resources."
  }

  # Mocked ARNs must be distinct, or the two checks above prove nothing.
  assert {
    condition = length(distinct(concat(
      [for queue in module.service_queue : queue.queue_arn],
      [for queue in module.service_queue : queue.dlq_arn],
      [for bucket in module.service_bucket : bucket.bucket_arn],
    ))) == 2 * length(module.service_queue) + length(module.service_bucket)
    error_message = "Mocked ARNs are not distinct."
  }

  assert {
    condition = alltrue([
      for key, tags in local.service_tags :
      tags.team == local.service_envs[key].team &&
      tags.service == local.service_envs[key].service &&
      tags.environment == local.service_envs[key].environment &&
      tags["cost-centre"] == local.service_envs[key].team &&
      length(tags) == 4
    ])
    error_message = "Every resource needs the four mandatory tags."
  }

  assert {
    condition     = toset(keys(module.access_test_queue)) == toset(["dev", "prod"]) && toset(keys(module.access_test_access)) == toset(["dev", "prod"])
    error_message = "access-test must keep its dev and prod instances alongside manifest services."
  }
}

# Longest names: 38 characters with a bucket, 40 for a queue only.
run "longest_service_names" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/limits"
  }

  assert {
    condition     = local.service_envs["bucket-name-limit-is-thirty-eight-char/prod"].bucket_name == "linkly-bucket-name-limit-is-thirty-eight-char-prod-264724983119"
    error_message = "The 38-character service's bucket name is wrong."
  }

  assert {
    condition = alltrue([
      for key, env in local.service_envs :
      length(env.bucket_name) <= 63 || !env.bucket
    ]) && length(local.service_envs["bucket-name-limit-is-thirty-eight-char/prod"].bucket_name) == 63
    error_message = "Bucket names must fit S3's 63-character limit, and the 38-character name must reach it exactly."
  }

  assert {
    condition = alltrue([
      for key, env in local.service_envs :
      length(env.role_name) <= 64 && length("${env.role_name}-access") <= 128 &&
      length("${env.queue_name}-dlq") <= 80 &&
      length(env.service_account) <= 63 && length(env.namespace) <= 63
    ])
    error_message = "Role, policy, queue and Kubernetes names must fit their AWS and Kubernetes limits."
  }

  assert {
    condition     = toset(keys(module.service_queue)) == toset(["queue-only-names-can-use-forty-character/dev", "queue-only-names-can-use-forty-character/prod"])
    error_message = "The 40-character queue-only service must be planned."
  }

  assert {
    condition     = local.service_envs["queue-only-names-can-use-forty-character/prod"].role_name == "linkly-svc-queue-only-names-can-use-forty-character-prod"
    error_message = "The 40-character service's role name is wrong."
  }
}

# The same cases are rendered through the shared Helm chart by
# tests/provisioning/test_service_account_names.sh and checked against
# resource_request.service_account_name in the Python tests.
run "service_accounts_match_the_shared_chart" {
  command = plan

  variables {
    service_manifest_dir = "tests/fixtures/service-accounts"
  }

  assert {
    condition     = local.manifest_service_accounts == jsondecode(file("${path.module}/tests/fixtures/service-account-names.json"))
    error_message = "Service account names differ from the expected chart names: ${jsonencode(local.manifest_service_accounts)}."
  }

  assert {
    condition = alltrue([
      for key, env in local.service_envs :
      env.service_account == jsondecode(file("${path.module}/tests/fixtures/service-account-names.json"))[env.service]
    ])
    error_message = "Every environment must use the chart's service account name."
  }
}


# Every service gets its own image repository and publishing role, with or without SQS/S3.
run "every_service_gets_an_image_repository" {
  command = apply

  variables {
    service_manifest_dir = "tests/fixtures/examples"
  }

  assert {
    condition     = toset(keys(module.service_ecr)) == toset(["billing-service", "orders", "reports"])
    error_message = "Every service needs exactly one image repository."
  }

  assert {
    condition = length(aws_iam_role.service_publisher) == 3 && alltrue([
      for service, role in aws_iam_role.service_publisher :
      role.name == "linkly-ecr-publish-${service}" &&
      role.permissions_boundary == "arn:aws:iam::264724983119:policy/linkly-ecr-publish-boundary"
    ])
    error_message = "Publishing roles must be linkly-ecr-publish-<service> and carry the publishing boundary."
  }
}

# A service with no queue or bucket still gets ECR, and makes no Pod Identity (EKS) change.
run "image_only_service" {
  command = apply

  variables {
    service_manifest_dir = "tests/fixtures/image-only"
  }

  assert {
    condition     = toset(keys(module.service_ecr)) == toset(["orders"]) && length(aws_iam_role.service_publisher) == 1
    error_message = "An image-only service must still get its repository and publishing role."
  }

  assert {
    condition     = length(module.service_queue) == 0 && length(module.service_bucket) == 0 && length(module.service_access) == 0
    error_message = "An image-only service must not create queues, buckets or Pod Identity."
  }
}

run "application_secret_grants" {
  command = plan

  assert {
    condition = toset(
      local.service_access_resources["eid-e2e-web/dev"].secret_arns
      ) == toset([
        "arn:aws:secretsmanager:eu-west-2:264724983119:secret:linkly/apps/growth/eid-e2e-web/dev/teambravo-91-test-d7M245"
    ])

    error_message = "The demo dev service must receive its exact approved secret ARN."
  }

  assert {
    condition = length(
      local.service_access_resources["eid-e2e-web/prod"].secret_arns
    ) == 0

    error_message = "The demo secret must not be granted to production."
  }

  assert {
    condition = alltrue([
      for key, resources in local.service_access_resources :
      key == "eid-e2e-web/dev" || length(resources.secret_arns) == 0
    ])

    error_message = "No other service environment may receive the test secret."
  }
}
