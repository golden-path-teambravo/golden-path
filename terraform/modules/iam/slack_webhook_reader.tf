locals {
  slack_webhook_reader_enabled = var.slack_webhook_reader != null
}

data "aws_iam_policy_document" "slack_webhook_reader_trust" {
  count = local.slack_webhook_reader_enabled ? 1 : 0

  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "AWS"
      identifiers = [var.slack_webhook_reader.principal_arn]
    }
  }
}

resource "aws_iam_role" "slack_webhook_reader" {
  count = local.slack_webhook_reader_enabled ? 1 : 0

  name               = "${var.project_name}-slack-webhook-reader-role"
  assume_role_policy = data.aws_iam_policy_document.slack_webhook_reader_trust[0].json

  tags = merge(var.tags, {
    service = "slack-webhook-reader"
  })
}

data "aws_iam_policy_document" "slack_webhook_reader" {
  count = local.slack_webhook_reader_enabled ? 1 : 0

  statement {
    sid       = "ReadSlackWebhookSecret"
    effect    = "Allow"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [var.slack_webhook_reader.secret_arn]
  }
}

resource "aws_iam_role_policy" "slack_webhook_reader" {
  count = local.slack_webhook_reader_enabled ? 1 : 0

  name   = "${var.project_name}-slack-webhook-reader"
  role   = aws_iam_role.slack_webhook_reader[0].id
  policy = data.aws_iam_policy_document.slack_webhook_reader[0].json
}
