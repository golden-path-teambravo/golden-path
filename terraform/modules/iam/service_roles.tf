# Permissions boundary for every service role (linkly-svc-*) created by the resource pipeline
data "aws_iam_policy_document" "service_boundary" {
  statement {
    sid    = "UseServiceQueues"
    effect = "Allow"

    actions = [
      "sqs:SendMessage",
      "sqs:ReceiveMessage",
      "sqs:DeleteMessage",
      "sqs:ChangeMessageVisibility",
      "sqs:GetQueueAttributes",
      "sqs:GetQueueUrl"
    ]

    resources = [
      "arn:aws:sqs:${var.aws_region}:${data.aws_caller_identity.current.account_id}:${var.project_name}-*"
    ]
  }

  statement {
    sid       = "ListServiceBuckets"
    effect    = "Allow"
    actions   = ["s3:ListBucket"]
    resources = ["arn:aws:s3:::${var.project_name}-*"]
  }

  statement {
    sid    = "UseServiceObjects"
    effect = "Allow"

    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:DeleteObject"
    ]

    resources = ["arn:aws:s3:::${var.project_name}-*/*"]
  }

  # Automatic access tests (TEAMBRAVO-117) remove every object version and
  # delete marker they create. Only keys under the test prefix: application
  # data keeps the permissions above and nothing more.
  statement {
    sid       = "CleanUpAccessTestVersions"
    effect    = "Allow"
    actions   = ["s3:DeleteObjectVersion"]
    resources = ["arn:aws:s3:::${var.project_name}-*/_linkly-access-test/*"]
  }

  statement {
    sid       = "ListAccessTestVersions"
    effect    = "Allow"
    actions   = ["s3:ListBucketVersions"]
    resources = ["arn:aws:s3:::${var.project_name}-*"]

    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["_linkly-access-test/*"]
    }
  }

  # The state bucket also matches the project prefix: services never touch it
  statement {
    sid     = "DenyStateBucket"
    effect  = "Deny"
    actions = ["s3:*"]

    resources = [
      "arn:aws:s3:::${var.state_bucket_name}",
      "arn:aws:s3:::${var.state_bucket_name}/*"
    ]
  }

  statement {
    sid    = "ReadServiceSecrets"
    effect = "Allow"

    actions = [
      "secretsmanager:GetSecretValue",
      "secretsmanager:DescribeSecret"
    ]

    resources = [
      "arn:aws:secretsmanager:${var.aws_region}:${data.aws_caller_identity.current.account_id}:secret:${var.project_name}/apps/&{aws:PrincipalTag/team}/&{aws:PrincipalTag/service}/&{aws:PrincipalTag/environment}/*"
    ]
  }
}

resource "aws_iam_policy" "service_boundary" {
  name        = "${var.project_name}-svc-boundary"
  description = "Maximum permissions for service roles created by the resource request pipeline"
  policy      = data.aws_iam_policy_document.service_boundary.json

  tags = var.tags
}
