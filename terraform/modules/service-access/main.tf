locals {
  role_name = "${var.project_name}-svc-${var.service}-${var.environment}"
}

# Only this service's pods, in its namespace with its service account, can use the role
data "aws_iam_policy_document" "trust" {
  statement {
    effect = "Allow"

    actions = [
      "sts:AssumeRole",
      "sts:TagSession"
    ]

    principals {
      type        = "Service"
      identifiers = ["pods.eks.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/kubernetes-namespace"
      values   = [var.namespace]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/kubernetes-service-account"
      values   = [var.service_account]
    }
  }
}

# Access to this service's own queues, buckets and secrets only
data "aws_iam_policy_document" "access" {
  dynamic "statement" {
    for_each = length(var.queue_arns) > 0 ? [1] : []

    content {
      sid    = "UseOwnQueues"
      effect = "Allow"

      actions = [
        "sqs:SendMessage",
        "sqs:ReceiveMessage",
        "sqs:DeleteMessage",
        "sqs:ChangeMessageVisibility",
        "sqs:GetQueueAttributes",
        "sqs:GetQueueUrl"
      ]

      resources = var.queue_arns
    }
  }

  dynamic "statement" {
    for_each = length(var.bucket_arns) > 0 ? [1] : []

    content {
      sid       = "ListOwnBuckets"
      effect    = "Allow"
      actions   = ["s3:ListBucket"]
      resources = var.bucket_arns
    }
  }

  dynamic "statement" {
    for_each = length(var.bucket_arns) > 0 ? [1] : []

    content {
      sid    = "UseOwnObjects"
      effect = "Allow"

      actions = [
        "s3:GetObject",
        "s3:PutObject",
        "s3:DeleteObject"
      ]

      resources = [for arn in var.bucket_arns : "${arn}/*"]
    }
  }

  # The automatic access test (TEAMBRAVO-117) removes the object versions and
  # delete markers it creates, only under its own prefix
  dynamic "statement" {
    for_each = length(var.bucket_arns) > 0 ? [1] : []

    content {
      sid       = "CleanUpAccessTestVersions"
      effect    = "Allow"
      actions   = ["s3:DeleteObjectVersion"]
      resources = [for arn in var.bucket_arns : "${arn}/_linkly-access-test/*"]
    }
  }

  dynamic "statement" {
    for_each = length(var.bucket_arns) > 0 ? [1] : []

    content {
      sid       = "ListAccessTestVersions"
      effect    = "Allow"
      actions   = ["s3:ListBucketVersions"]
      resources = var.bucket_arns

      condition {
        test     = "StringLike"
        variable = "s3:prefix"
        values   = ["_linkly-access-test/*"]
      }
    }
  }

  dynamic "statement" {
    for_each = length(var.secret_arns) > 0 ? [1] : []

    content {
      sid    = "ReadOwnSecrets"
      effect = "Allow"

      actions = [
        "secretsmanager:GetSecretValue",
        "secretsmanager:DescribeSecret"
      ]

      resources = var.secret_arns
    }
  }
}

# The service role, always created with the service permissions boundary
resource "aws_iam_role" "this" {
  name                 = local.role_name
  assume_role_policy   = data.aws_iam_policy_document.trust.json
  permissions_boundary = var.boundary_arn

  tags = var.tags
}

resource "aws_iam_role_policy" "this" {
  name   = "${local.role_name}-access"
  role   = aws_iam_role.this.id
  policy = data.aws_iam_policy_document.access.json
}

# Link the role to the service's Kubernetes service account
resource "aws_eks_pod_identity_association" "this" {
  cluster_name    = var.cluster_name
  namespace       = var.namespace
  service_account = var.service_account
  role_arn        = aws_iam_role.this.arn

  tags = var.tags

  depends_on = [aws_iam_role_policy.this]
}
