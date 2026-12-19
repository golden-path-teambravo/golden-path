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
}

resource "aws_iam_policy" "service_boundary" {
  name        = "${var.project_name}-svc-boundary"
  description = "Maximum permissions for service roles created by the resource request pipeline"
  policy      = data.aws_iam_policy_document.service_boundary.json

  tags = var.tags
}