# Lets golden-path workflows on main see which images each service has published,
# so the platform can propose GitOps updates.
# Read-only: it can list and describe images, never push, pull or delete.
data "aws_iam_policy_document" "ecr_image_reader_trust" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = ["repo:${var.github_repository}:ref:refs/heads/main"]
    }
  }
}

resource "aws_iam_role" "ecr_image_reader" {
  name               = "${var.project_name}-ecr-image-reader"
  assume_role_policy = data.aws_iam_policy_document.ecr_image_reader_trust.json

  tags = var.tags
}

data "aws_iam_policy_document" "ecr_image_reader_permissions" {
  statement {
    sid     = "DescribeServiceImages"
    effect  = "Allow"
    actions = ["ecr:DescribeImages"]

    resources = [
      "arn:aws:ecr:${var.aws_region}:${data.aws_caller_identity.current.account_id}:repository/${var.project_name}/*"
    ]
  }
}

resource "aws_iam_role_policy" "ecr_image_reader" {
  name   = "${var.project_name}-ecr-image-reader"
  role   = aws_iam_role.ecr_image_reader.name
  policy = data.aws_iam_policy_document.ecr_image_reader_permissions.json
}
