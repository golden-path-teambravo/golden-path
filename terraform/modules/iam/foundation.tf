# Terraform plan trust policy
data "aws_iam_policy_document" "terraform_plan" {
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
        "repo:${var.github_repository}:pull_request",
        "repo:${var.github_repository}:ref:refs/heads/main"
      ]
    }
  }
}

# Terraform plan IAM role
resource "aws_iam_role" "terraform_plan" {
  name                 = "${var.project_name}-terraform-plan-role"
  assume_role_policy   = data.aws_iam_policy_document.terraform_plan.json
  permissions_boundary = aws_iam_policy.plan_boundary.arn

  tags = var.tags
}

# Terraform apply trust policy
data "aws_iam_policy_document" "terraform_apply" {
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
      values   = ["repo:${var.github_repository}:environment:foundation"]
    }
  }
}

# Terraform apply IAM role
resource "aws_iam_role" "terraform_apply" {
  name                 = "${var.project_name}-terraform-apply-role"
  assume_role_policy   = data.aws_iam_policy_document.terraform_apply.json
  permissions_boundary = aws_iam_policy.foundation_boundary.arn

  tags = var.tags
}