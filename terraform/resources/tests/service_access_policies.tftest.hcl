# Offline checks for the policies a manifest service's role receives.
# The real AWS provider renders the policy documents; no AWS API is called:
# credentials are fake, account lookups are skipped and every run is a plan.
# Each run gives the service-access module the inputs services.tf passes for
# one service environment, as checked in service_manifests.tftest.hcl.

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
  project_name = "linkly"
  cluster_name = "linkly-eks"
  boundary_arn = "arn:aws:iam::264724983119:policy/linkly-svc-boundary"
}

run "queue_only_role" {
  command = plan

  module {
    source = "../modules/service-access"
  }

  variables {
    service         = "orders"
    environment     = "dev"
    namespace       = "links-dev"
    service_account = "orders-service"
    queue_arns      = ["arn:aws:sqs:eu-west-2:264724983119:linkly-orders-dev"]
    bucket_arns     = []

    tags = {
      team        = "links"
      service     = "orders"
      environment = "dev"
      cost-centre = "links"
    }
  }

  assert {
    condition = jsondecode(data.aws_iam_policy_document.access.json).Statement == [{
      Sid    = "UseOwnQueues"
      Effect = "Allow"
      Action = [
        "sqs:SendMessage", "sqs:ReceiveMessage", "sqs:GetQueueUrl",
        "sqs:GetQueueAttributes", "sqs:DeleteMessage", "sqs:ChangeMessageVisibility",
      ]
      Resource = "arn:aws:sqs:eu-west-2:264724983119:linkly-orders-dev"
    }]
    error_message = "Unexpected queue policy: ${data.aws_iam_policy_document.access.json}"
  }

  assert {
    condition     = !strcontains(data.aws_iam_policy_document.access.json, "-dlq") && !strcontains(data.aws_iam_policy_document.access.json, "*")
    error_message = "The role must not reach a dead-letter queue or use wildcards."
  }

  assert {
    condition = jsondecode(data.aws_iam_policy_document.trust.json).Statement == [{
      Effect    = "Allow"
      Action    = ["sts:TagSession", "sts:AssumeRole"]
      Principal = { Service = "pods.eks.amazonaws.com" }
      Condition = {
        StringEquals = {
          "aws:RequestTag/kubernetes-namespace"       = "links-dev"
          "aws:RequestTag/kubernetes-service-account" = "orders-service"
        }
      }
    }]
    error_message = "Unexpected trust policy: ${data.aws_iam_policy_document.trust.json}"
  }

  assert {
    condition     = aws_iam_role.this.name == "linkly-svc-orders-dev" && aws_iam_role.this.permissions_boundary == "arn:aws:iam::264724983119:policy/linkly-svc-boundary"
    error_message = "The role must be named for its service and environment and carry the service boundary."
  }

  assert {
    condition = alltrue([
      aws_eks_pod_identity_association.this.cluster_name == "linkly-eks",
      aws_eks_pod_identity_association.this.namespace == "links-dev",
      aws_eks_pod_identity_association.this.service_account == "orders-service",
    ])
    error_message = "The association must target the service's own namespace and service account."
  }
}

run "bucket_only_role" {
  command = plan

  module {
    source = "../modules/service-access"
  }

  variables {
    service         = "reports"
    environment     = "prod"
    namespace       = "analytics-prod"
    service_account = "reports-service"
    queue_arns      = []
    bucket_arns     = ["arn:aws:s3:::linkly-reports-prod-264724983119"]

    tags = {
      team        = "analytics"
      service     = "reports"
      environment = "prod"
      cost-centre = "analytics"
    }
  }

  assert {
    condition = jsondecode(data.aws_iam_policy_document.access.json).Statement == [
      {
        Sid      = "ListOwnBuckets"
        Effect   = "Allow"
        Action   = "s3:ListBucket"
        Resource = "arn:aws:s3:::linkly-reports-prod-264724983119"
      },
      {
        Sid      = "UseOwnObjects"
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:GetObject", "s3:DeleteObject"]
        Resource = "arn:aws:s3:::linkly-reports-prod-264724983119/*"
      },
      # The access test's own cleanup (TEAMBRAVO-117): test prefix only
      {
        Sid      = "CleanUpAccessTestVersions"
        Effect   = "Allow"
        Action   = "s3:DeleteObjectVersion"
        Resource = "arn:aws:s3:::linkly-reports-prod-264724983119/_linkly-access-test/*"
      },
      {
        Sid       = "ListAccessTestVersions"
        Effect    = "Allow"
        Action    = "s3:ListBucketVersions"
        Resource  = "arn:aws:s3:::linkly-reports-prod-264724983119"
        Condition = { StringLike = { "s3:prefix" = "_linkly-access-test/*" } }
      },
    ]
    error_message = "Unexpected bucket policy: ${data.aws_iam_policy_document.access.json}"
  }

  assert {
    condition     = !strcontains(data.aws_iam_policy_document.access.json, "sqs:")
    error_message = "A bucket-only role must not have queue access."
  }
}

run "combined_role" {
  command = plan

  module {
    source = "../modules/service-access"
  }

  variables {
    service         = "billing-service"
    environment     = "prod"
    namespace       = "accounts-prod"
    service_account = "billing-service"
    queue_arns      = ["arn:aws:sqs:eu-west-2:264724983119:linkly-billing-service-prod"]
    bucket_arns     = ["arn:aws:s3:::linkly-billing-service-prod-264724983119"]

    tags = {
      team        = "accounts"
      service     = "billing-service"
      environment = "prod"
      cost-centre = "accounts"
    }
  }

  assert {
    condition = toset(flatten([
      for statement in jsondecode(data.aws_iam_policy_document.access.json).Statement : statement.Resource
      ])) == toset([
      "arn:aws:sqs:eu-west-2:264724983119:linkly-billing-service-prod",
      "arn:aws:s3:::linkly-billing-service-prod-264724983119",
      "arn:aws:s3:::linkly-billing-service-prod-264724983119/*",
      "arn:aws:s3:::linkly-billing-service-prod-264724983119/_linkly-access-test/*",
    ])
    error_message = "A combined role must reach only its own queue and bucket: ${data.aws_iam_policy_document.access.json}"
  }

  assert {
    condition     = !strcontains(data.aws_iam_policy_document.access.json, "-dev") && !strcontains(data.aws_iam_policy_document.access.json, "-dlq")
    error_message = "A prod role must not reach dev resources or a dead-letter queue."
  }
}
