# Worker trust policy
data "aws_iam_policy_document" "worker_trust" {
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

    # Restrict access to the links squad dev namespace
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/kubernetes-namespace"
      values   = ["links-dev"]
    }

    # Restrict access to the worker service account
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/kubernetes-service-account"
      values   = ["hello-worker-service"]
    }
  }
}

# Worker IAM role
resource "aws_iam_role" "worker" {
  name               = "${var.project_name}-hello-worker-role"
  assume_role_policy = data.aws_iam_policy_document.worker_trust.json
  tags               = var.tags
}

# Worker queue permissions: one queue only
data "aws_iam_policy_document" "worker_queue" {
  statement {
    effect = "Allow"

    actions = [
      "sqs:ReceiveMessage",
      "sqs:DeleteMessage",
      "sqs:GetQueueAttributes"
    ]

    resources = [
      "arn:aws:sqs:${var.aws_region}:${data.aws_caller_identity.current.account_id}:${var.project_name}-hello-worker"
    ]
  }
}

resource "aws_iam_role_policy" "worker_queue" {
  name   = "${var.project_name}-hello-worker-queue"
  role   = aws_iam_role.worker.id
  policy = data.aws_iam_policy_document.worker_queue.json
}