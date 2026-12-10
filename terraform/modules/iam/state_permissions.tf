data "aws_iam_policy_document" "state_access" {
  statement {
    sid     = "ListStateBucket"
    effect  = "Allow"
    actions = ["s3:ListBucket"]

    resources = [
      "arn:aws:s3:::${var.state_bucket_name}"
    ]

    condition {
      test     = "StringEquals"
      variable = "s3:prefix"

      values = [
        var.platform_state_key,
        "${var.platform_state_key}.tflock",
        var.foundation_state_key
      ]
    }
  }

  statement {
    sid     = "ReadPlatformState"
    effect  = "Allow"
    actions = ["s3:GetObject"]

    resources = [
      "arn:aws:s3:::${var.state_bucket_name}/${var.platform_state_key}"
    ]
  }

  statement {
    sid     = "ReadFoundationState"
    effect  = "Allow"
    actions = ["s3:GetObject"]

    resources = [
      "arn:aws:s3:::${var.state_bucket_name}/${var.foundation_state_key}"
    ]
  }

  statement {
    sid    = "ManageStateLock"
    effect = "Allow"

    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:DeleteObject"
    ]

    resources = [
      "arn:aws:s3:::${var.state_bucket_name}/${var.platform_state_key}.tflock"
    ]
  }
}

data "aws_iam_policy_document" "state_write" {
  statement {
    sid     = "WritePlatformState"
    effect  = "Allow"
    actions = ["s3:PutObject"]

    resources = [
      "arn:aws:s3:::${var.state_bucket_name}/${var.platform_state_key}"
    ]
  }
}
