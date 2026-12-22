# Trust GitHub Actions for approved service publishing.
data "aws_iam_policy_document" "ecr_publish_trust" {
  for_each = var.ecr_publishers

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
      values = [
        "repo:${coalesce(each.value.github_repository, var.github_repository)}:environment:${each.value.environment}"
      ]
    }
  }
}

# Create one publishing role per service.
resource "aws_iam_role" "ecr_publisher" {
  for_each = var.ecr_publishers

  name               = "${var.project_name}-ecr-publish-${each.key}"
  assume_role_policy = data.aws_iam_policy_document.ecr_publish_trust[each.key].json

  tags = merge(var.tags, {
    team        = each.value.team
    service     = each.key
    cost-centre = each.value.cost_centre
  })
}

# Restrict image publishing to the service's own repository.
data "aws_iam_policy_document" "ecr_publish_permissions" {
  for_each = var.ecr_publishers

  statement {
    sid    = "AuthenticateECR"
    effect = "Allow"

    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }

  statement {
    sid    = "PublishServiceImages"
    effect = "Allow"

    actions = [
      "ecr:BatchCheckLayerAvailability",
      "ecr:InitiateLayerUpload",
      "ecr:UploadLayerPart",
      "ecr:CompleteLayerUpload",
      "ecr:PutImage",
      "ecr:BatchGetImage",
      "ecr:DescribeImages"
    ]

    resources = [
      "arn:aws:ecr:${var.aws_region}:${data.aws_caller_identity.current.account_id}:repository/${var.project_name}/${each.key}"
    ]
  }
}

# Attach repository-specific permissions to each role.
resource "aws_iam_role_policy" "ecr_publisher" {
  for_each = var.ecr_publishers

  name   = "${var.project_name}-ecr-publish-${each.key}"
  role   = aws_iam_role.ecr_publisher[each.key].name
  policy = data.aws_iam_policy_document.ecr_publish_permissions[each.key].json
}