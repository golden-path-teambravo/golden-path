# Each service's image repository and the role its own repository's CI uses to
# publish there. Created for every valid manifest, with or without SQS/S3, so a
# new service needs no foundation apply. The resource pipeline may only create
# publishing roles that carry the publishing boundary (terraform/modules/iam).

locals {
  aws_region               = "eu-west-2"
  github_oidc_provider_arn = "arn:aws:iam::${data.aws_caller_identity.current.account_id}:oidc-provider/token.actions.githubusercontent.com"
  publish_boundary_arn     = "arn:aws:iam::${data.aws_caller_identity.current.account_id}:policy/${local.project_name}-ecr-publish-boundary"
}

module "service_ecr" {
  source   = "../modules/ecr"
  for_each = local.valid_manifests

  name = "${local.project_name}/${each.key}"

  tags = {
    team        = each.value.team
    service     = each.key
    environment = "shared"
    cost-centre = each.value.team
  }

  depends_on = [data.aws_partition.service_manifests]
}

# Trust only the service's own repository, from its main-only ecr-<service> environment.
data "aws_iam_policy_document" "service_publish_trust" {
  for_each = local.valid_manifests

  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [local.github_oidc_provider_arn]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = ["repo:${each.value.github_repository}:environment:ecr-${each.key}"]
    }
  }
}

resource "aws_iam_role" "service_publisher" {
  for_each = local.valid_manifests

  name                 = "${local.project_name}-ecr-publish-${each.key}"
  assume_role_policy   = data.aws_iam_policy_document.service_publish_trust[each.key].json
  permissions_boundary = local.publish_boundary_arn

  tags = {
    team        = each.value.team
    service     = each.key
    environment = "shared"
    cost-centre = each.value.team
  }

  depends_on = [data.aws_partition.service_manifests]
}

# Push only to the service's own repository.
data "aws_iam_policy_document" "service_publish_permissions" {
  for_each = local.valid_manifests

  statement {
    sid       = "AuthenticateECR"
    effect    = "Allow"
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
      "arn:aws:ecr:${local.aws_region}:${data.aws_caller_identity.current.account_id}:repository/${local.project_name}/${each.key}"
    ]
  }
}

resource "aws_iam_role_policy" "service_publisher" {
  for_each = local.valid_manifests

  name   = "${local.project_name}-ecr-publish-${each.key}"
  role   = aws_iam_role.service_publisher[each.key].name
  policy = data.aws_iam_policy_document.service_publish_permissions[each.key].json
}
