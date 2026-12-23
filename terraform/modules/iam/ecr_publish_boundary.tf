# Most a service publishing role created by the resource pipeline can ever do:
# push and read images in the project's own repositories.
data "aws_iam_policy_document" "ecr_publish_boundary" {
  statement {
    sid       = "AuthenticateECR"
    effect    = "Allow"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }

  statement {
    sid    = "PublishProjectImages"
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
      "arn:aws:ecr:${var.aws_region}:${data.aws_caller_identity.current.account_id}:repository/${var.project_name}/*"
    ]
  }
}

resource "aws_iam_policy" "ecr_publish_boundary" {
  name        = "${var.project_name}-ecr-publish-boundary"
  description = "Maximum permissions for service publishing roles created by the resource request pipeline"
  policy      = data.aws_iam_policy_document.ecr_publish_boundary.json

  tags = var.tags
}