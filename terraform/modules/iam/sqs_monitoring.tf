# SQS monitoring (TEAMBRAVO-96)
data "aws_iam_policy_document" "sqs_monitoring_trust" {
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
      variable = "aws:RequestTag/eks-cluster-name"
      values   = ["${var.project_name}-eks"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/kubernetes-namespace"
      values   = ["monitoring"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/kubernetes-service-account"
      values   = ["sqs-monitoring"]
    }
  }
}

resource "aws_iam_role" "sqs_monitoring" {
  name               = "${var.project_name}-sqs-monitoring-role"
  assume_role_policy = data.aws_iam_policy_document.sqs_monitoring_trust.json

  tags = merge(var.tags, {
    service = "sqs-monitoring"
  })
}

data "aws_iam_policy_document" "sqs_monitoring" {
  statement {
    sid    = "DiscoverAndReadMetrics"
    effect = "Allow"
    actions = [
      "cloudwatch:GetMetricStatistics",
      "cloudwatch:GetMetricData",
      "cloudwatch:ListMetrics",
      "tag:GetResources"
    ]
    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = [var.aws_region]
    }
  }
}

resource "aws_iam_role_policy" "sqs_monitoring" {
  name   = "${var.project_name}-sqs-monitoring"
  role   = aws_iam_role.sqs_monitoring.id
  policy = data.aws_iam_policy_document.sqs_monitoring.json
}
