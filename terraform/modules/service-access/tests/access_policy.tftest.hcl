# Offline checks for a service role's access policy (TEAMBRAVO-117).
# The real AWS provider renders the policy documents; no AWS API is called:
# credentials are fake and plan only evaluates the documents.
# Run from terraform/modules/service-access:
#   terraform init -backend=false && terraform test

provider "aws" {
  region                      = "eu-west-2"
  access_key                  = "offline-test"
  secret_key                  = "offline-test"
  skip_credentials_validation = true
  skip_requesting_account_id  = true
  skip_metadata_api_check     = true
  skip_region_validation      = true
}

variables {
  project_name    = "linkly"
  service         = "orders-api"
  environment     = "dev"
  namespace       = "growth-dev"
  service_account = "orders-api-service"
  cluster_name    = "linkly-eks"
  boundary_arn    = "arn:aws:iam::111122223333:policy/linkly-svc-boundary"
  queue_arns      = ["arn:aws:sqs:eu-west-2:111122223333:linkly-orders-api-dev"]
  bucket_arns     = ["arn:aws:s3:::linkly-orders-api-dev-111122223333"]

  tags = {
    team        = "growth"
    service     = "orders-api"
    environment = "dev"
    cost-centre = "growth"
  }
}

run "bucket_access_test_cleanup" {
  command = plan

  # Version deletes only under the test prefix of the service's own bucket
  assert {
    condition = [
      for s in jsondecode(aws_iam_role_policy.this.policy).Statement : flatten([s.Resource])
      if try(s.Sid, "") == "CleanUpAccessTestVersions" && s.Effect == "Allow" &&
      flatten([s.Action]) == ["s3:DeleteObjectVersion"] && !can(s.Condition)
    ] == [["arn:aws:s3:::linkly-orders-api-dev-111122223333/_linkly-access-test/*"]]
    error_message = "DeleteObjectVersion must cover only the test prefix of the service's own bucket."
  }

  # Version listing only on the service's own bucket and only for the test prefix
  assert {
    condition = [
      for s in jsondecode(aws_iam_role_policy.this.policy).Statement : flatten([s.Resource])
      if try(s.Sid, "") == "ListAccessTestVersions" && s.Effect == "Allow" &&
      flatten([s.Action]) == ["s3:ListBucketVersions"] &&
      keys(s.Condition) == ["StringLike"] && keys(s.Condition.StringLike) == ["s3:prefix"] &&
      flatten([s.Condition.StringLike["s3:prefix"]]) == ["_linkly-access-test/*"]
    ] == [["arn:aws:s3:::linkly-orders-api-dev-111122223333"]]
    error_message = "ListBucketVersions must cover only the service's own bucket, with s3:prefix _linkly-access-test/*."
  }

  # Nothing else allows version actions or wildcards
  assert {
    condition = alltrue(flatten([
      for s in jsondecode(aws_iam_role_policy.this.policy).Statement : [
        for a in flatten([s.Action]) :
        !strcontains(a, "*") && (!contains(["s3:DeleteObjectVersion", "s3:ListBucketVersions"], a) ||
        contains(["CleanUpAccessTestVersions", "ListAccessTestVersions"], try(s.Sid, "")))
      ]
    ]))
    error_message = "Only the two access-test statements may allow S3 version actions, and no action may use a wildcard."
  }

  # Application objects keep exactly the permissions they had
  assert {
    condition = jsonencode([
      for s in jsondecode(aws_iam_role_policy.this.policy).Statement : [sort(flatten([s.Action])), flatten([s.Resource])]
      if try(s.Sid, "") == "UseOwnObjects"
    ]) == jsonencode([[["s3:DeleteObject", "s3:GetObject", "s3:PutObject"], ["arn:aws:s3:::linkly-orders-api-dev-111122223333/*"]]])
    error_message = "The application object permissions must not change."
  }

  # Queue permissions are unchanged: the access test reads attributes only, but
  # the service itself keeps its message permissions
  assert {
    condition = [
      for s in jsondecode(aws_iam_role_policy.this.policy).Statement : flatten([s.Resource])
      if try(s.Sid, "") == "UseOwnQueues"
    ] == [["arn:aws:sqs:eu-west-2:111122223333:linkly-orders-api-dev"]]
    error_message = "The queue statement must still cover only the service's own queue."
  }
}

run "queue_only_has_no_s3_statements" {
  command = plan

  variables {
    bucket_arns = []
  }

  assert {
    condition = length([
      for s in jsondecode(aws_iam_role_policy.this.policy).Statement : s
      if anytrue([for a in flatten([s.Action]) : startswith(a, "s3:")])
    ]) == 0
    error_message = "A service without a bucket must get no S3 permissions."
  }
}

run "secret_only_role" {
  command = plan

  variables {
    queue_arns  = []
    bucket_arns = []

    secret_arns = [
      "arn:aws:secretsmanager:eu-west-2:111122223333:secret:linkly/apps/growth/orders-api/dev/config-AbCdEf"
    ]
  }

  assert {
    condition = jsonencode(
      jsondecode(aws_iam_role_policy.this.policy).Statement
      ) == jsonencode([{
        Sid    = "ReadOwnSecrets"
        Effect = "Allow"
        Action = [
          "secretsmanager:GetSecretValue",
          "secretsmanager:DescribeSecret"
        ]
        Resource = "arn:aws:secretsmanager:eu-west-2:111122223333:secret:linkly/apps/growth/orders-api/dev/config-AbCdEf"
    }])

    error_message = "A secret-only role must have read access to its authorised secret only."
  }
}

run "reject_other_service_secret" {
  command = plan

  variables {
    secret_arns = [
      "arn:aws:secretsmanager:eu-west-2:111122223333:secret:linkly/apps/growth/campaigns/dev/config-AbCdEf"
    ]
  }

  expect_failures = [var.secret_arns]
}

run "reject_other_environment_secret" {
  command = plan

  variables {
    secret_arns = [
      "arn:aws:secretsmanager:eu-west-2:111122223333:secret:linkly/apps/growth/orders-api/prod/config-AbCdEf"
    ]
  }

  expect_failures = [var.secret_arns]
}
run "reject_wildcard_secret" {
  command = plan

  variables {
    secret_arns = [
      "arn:aws:secretsmanager:eu-west-2:111122223333:secret:linkly/apps/growth/orders-api/dev/*"
    ]
  }

  expect_failures = [var.secret_arns]
}

run "no_secret_requested" {
  command = plan

  variables {
    secret_arns = []
  }

  assert {
    condition = !strcontains(
      aws_iam_role_policy.this.policy,
      "secretsmanager:"
    )

    error_message = "Services without requested secrets must not receive Secrets Manager permissions."
  }
}
