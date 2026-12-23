# Resource request pipeline: read its own Terraform state and manage its lock
data "aws_iam_policy_document" "resources_state_access" {
  statement {
    sid     = "ListResourcesState"
    effect  = "Allow"
    actions = ["s3:ListBucket"]

    resources = [
      "arn:aws:s3:::${var.state_bucket_name}"
    ]

    condition {
      test     = "StringEquals"
      variable = "s3:prefix"

      values = [
        var.resources_state_key,
        "${var.resources_state_key}.tflock"
      ]
    }
  }

  statement {
    sid     = "ReadResourcesState"
    effect  = "Allow"
    actions = ["s3:GetObject"]

    resources = [
      "arn:aws:s3:::${var.state_bucket_name}/${var.resources_state_key}"
    ]
  }

  statement {
    sid    = "ManageResourcesStateLock"
    effect = "Allow"

    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:DeleteObject"
    ]

    resources = [
      "arn:aws:s3:::${var.state_bucket_name}/${var.resources_state_key}.tflock"
    ]
  }
}

# Resource request pipeline: write its own Terraform state (apply only)
data "aws_iam_policy_document" "resources_state_write" {
  statement {
    sid     = "WriteResourcesState"
    effect  = "Allow"
    actions = ["s3:PutObject"]

    resources = [
      "arn:aws:s3:::${var.state_bucket_name}/${var.resources_state_key}"
    ]
  }
}

# Resource request plan permissions: read queues and buckets, read own state
data "aws_iam_policy_document" "resources_plan_permissions" {
  source_policy_documents = [
    data.aws_iam_policy_document.resources_state_access.json
  ]

  statement {
    sid    = "ReadServiceQueues"
    effect = "Allow"

    actions = [
      "sqs:GetQueueAttributes",
      "sqs:GetQueueUrl",
      "sqs:ListQueueTags"
    ]

    resources = [
      "arn:aws:sqs:${var.aws_region}:${data.aws_caller_identity.current.account_id}:${var.project_name}-*"
    ]
  }

  statement {
    sid    = "ReadServiceBuckets"
    effect = "Allow"

    actions = [
      "s3:ListBucket",
      "s3:GetBucket*",
      "s3:GetEncryptionConfiguration",
      "s3:GetLifecycleConfiguration",
      "s3:GetAccelerateConfiguration",
      "s3:GetReplicationConfiguration"
    ]

    resources = [
      "arn:aws:s3:::${var.project_name}-*"
    ]
  }
  statement {
    sid    = "ReadServiceRepositories"
    effect = "Allow"

    actions = [
      "ecr:DescribeRepositories",
      "ecr:ListTagsForResource",
      "ecr:GetLifecyclePolicy"
    ]

    resources = [
      "arn:aws:ecr:${var.aws_region}:${data.aws_caller_identity.current.account_id}:repository/${var.project_name}/*"
    ]
  }

  # Read service roles and Pod Identity associations so plans can see what exists
  statement {
    sid    = "ReadServiceRoles"
    effect = "Allow"

    actions = [
      "iam:GetRole",
      "iam:GetRolePolicy",
      "iam:ListRolePolicies",
      "iam:ListAttachedRolePolicies",
      "iam:ListInstanceProfilesForRole"
    ]

    resources = [
      "arn:aws:iam::${data.aws_caller_identity.current.account_id}:role/${var.project_name}-svc-*",
      "arn:aws:iam::${data.aws_caller_identity.current.account_id}:role/${var.project_name}-ecr-publish-*"
    ]
  }

  statement {
    sid    = "ReadPodIdentityAssociations"
    effect = "Allow"

    actions = [
      "eks:DescribePodIdentityAssociation",
      "eks:ListPodIdentityAssociations"
    ]

    resources = [
      "arn:aws:eks:${var.aws_region}:${data.aws_caller_identity.current.account_id}:cluster/${var.project_name}-eks",
      "arn:aws:eks:${var.aws_region}:${data.aws_caller_identity.current.account_id}:podidentityassociation/${var.project_name}-eks/*"
    ]
  }
}

# Resource request apply permissions: everything the plan key can do,
# plus create and manage project queues and buckets, and write own state
data "aws_iam_policy_document" "resources_apply_permissions" {
  source_policy_documents = [
    data.aws_iam_policy_document.resources_plan_permissions.json,
    data.aws_iam_policy_document.resources_state_write.json
  ]

  statement {
    sid    = "ManageServiceQueues"
    effect = "Allow"

    actions = [
      "sqs:CreateQueue",
      "sqs:DeleteQueue",
      "sqs:SetQueueAttributes",
      "sqs:TagQueue",
      "sqs:UntagQueue"
    ]

    resources = [
      "arn:aws:sqs:${var.aws_region}:${data.aws_caller_identity.current.account_id}:${var.project_name}-*"
    ]
  }

  statement {
    sid    = "ManageServiceBuckets"
    effect = "Allow"

    actions = [
      "s3:CreateBucket",
      "s3:DeleteBucket",
      "s3:PutBucketPolicy",
      "s3:DeleteBucketPolicy",
      "s3:PutBucketPublicAccessBlock",
      "s3:PutBucketOwnershipControls",
      "s3:PutEncryptionConfiguration",
      "s3:PutBucketVersioning",
      "s3:PutLifecycleConfiguration",
      "s3:PutBucketTagging"
    ]

    resources = [
      "arn:aws:s3:::${var.project_name}-*"
    ]
  }

  # Create service roles only named linkly-svc-* and only with the service boundary attached
  statement {
    sid       = "CreateServiceRoles"
    effect    = "Allow"
    actions   = ["iam:CreateRole"]
    resources = ["arn:aws:iam::${data.aws_caller_identity.current.account_id}:role/${var.project_name}-svc-*"]

    condition {
      test     = "StringEquals"
      variable = "iam:PermissionsBoundary"
      values   = [aws_iam_policy.service_boundary.arn]
    }
  }
  # Create and manage each service's own image repository
  statement {
    sid    = "ManageServiceRepositories"
    effect = "Allow"

    actions = [
      "ecr:CreateRepository",
      "ecr:DeleteRepository",
      "ecr:PutLifecyclePolicy",
      "ecr:DeleteLifecyclePolicy",
      "ecr:TagResource",
      "ecr:UntagResource"
    ]

    resources = [
      "arn:aws:ecr:${var.aws_region}:${data.aws_caller_identity.current.account_id}:repository/${var.project_name}/*"
    ]
  }

  # Create publishing roles only named linkly-ecr-publish-* and only with the publishing boundary attached
  statement {
    sid       = "CreatePublishRoles"
    effect    = "Allow"
    actions   = ["iam:CreateRole"]
    resources = ["arn:aws:iam::${data.aws_caller_identity.current.account_id}:role/${var.project_name}-ecr-publish-*"]

    condition {
      test     = "StringEquals"
      variable = "iam:PermissionsBoundary"
      values   = [aws_iam_policy.ecr_publish_boundary.arn]
    }
  }

  # Manage existing service roles and their inline permissions
  statement {
    sid    = "ManageServiceRoles"
    effect = "Allow"

    actions = [
      "iam:DeleteRole",
      "iam:PutRolePolicy",
      "iam:DeleteRolePolicy",
      "iam:UpdateAssumeRolePolicy",
      "iam:TagRole",
      "iam:UntagRole"
    ]

    resources = [
      "arn:aws:iam::${data.aws_caller_identity.current.account_id}:role/${var.project_name}-svc-*",
      "arn:aws:iam::${data.aws_caller_identity.current.account_id}:role/${var.project_name}-ecr-publish-*"
    ]
  }

  # Hand service roles to EKS Pod Identity only
  statement {
    sid       = "PassServiceRoles"
    effect    = "Allow"
    actions   = ["iam:PassRole"]
    resources = ["arn:aws:iam::${data.aws_caller_identity.current.account_id}:role/${var.project_name}-svc-*"]

    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["pods.eks.amazonaws.com"]
    }
  }

  # Link service roles to service accounts in the project cluster
  statement {
    sid    = "ManagePodIdentityAssociations"
    effect = "Allow"

    actions = [
      "eks:CreatePodIdentityAssociation",
      "eks:UpdatePodIdentityAssociation",
      "eks:DeletePodIdentityAssociation",
      "eks:TagResource",
      "eks:UntagResource"
    ]

    resources = [
      "arn:aws:eks:${var.aws_region}:${data.aws_caller_identity.current.account_id}:cluster/${var.project_name}-eks",
      "arn:aws:eks:${var.aws_region}:${data.aws_caller_identity.current.account_id}:podidentityassociation/${var.project_name}-eks/*"
    ]
  }
}

# Permissions boundary for both resource request roles: the most they can ever do
data "aws_iam_policy_document" "resources_boundary" {
  source_policy_documents = [
    data.aws_iam_policy_document.resources_apply_permissions.json
  ]

  # No IAM at all except on service roles named linkly-svc-*
  statement {
    sid     = "DenyIAMOutsideServiceRoles"
    effect  = "Deny"
    actions = ["iam:*"]
    not_resources = [
      "arn:aws:iam::${data.aws_caller_identity.current.account_id}:role/${var.project_name}-svc-*",
      "arn:aws:iam::${data.aws_caller_identity.current.account_id}:role/${var.project_name}-ecr-publish-*"
    ]
  }

  # Every service role must be created with the service boundary attached
  statement {
    sid       = "DenyServiceRolesWithoutBoundary"
    effect    = "Deny"
    actions   = ["iam:CreateRole"]
    resources = ["arn:aws:iam::${data.aws_caller_identity.current.account_id}:role/${var.project_name}-svc-*"]

    condition {
      test     = "StringNotEquals"
      variable = "iam:PermissionsBoundary"
      values   = [aws_iam_policy.service_boundary.arn]
    }
  }
  # Every publishing role must be created with the publishing boundary attached
  statement {
    sid       = "DenyPublishRolesWithoutBoundary"
    effect    = "Deny"
    actions   = ["iam:CreateRole"]
    resources = ["arn:aws:iam::${data.aws_caller_identity.current.account_id}:role/${var.project_name}-ecr-publish-*"]

    condition {
      test     = "StringNotEquals"
      variable = "iam:PermissionsBoundary"
      values   = [aws_iam_policy.ecr_publish_boundary.arn]
    }
  }

  # Never remove or replace a boundary, and never attach managed policies
  statement {
    sid    = "DenyBoundaryAndManagedPolicyChanges"
    effect = "Deny"

    actions = [
      "iam:PutRolePermissionsBoundary",
      "iam:DeleteRolePermissionsBoundary",
      "iam:AttachRolePolicy",
      "iam:DetachRolePolicy"
    ]

    resources = ["*"]
  }

  # Roles may only ever be handed to EKS Pod Identity
  statement {
    sid       = "DenyPassRoleOutsidePodIdentity"
    effect    = "Deny"
    actions   = ["iam:PassRole"]
    resources = ["*"]

    condition {
      test     = "StringNotEquals"
      variable = "iam:PassedToService"
      values   = ["pods.eks.amazonaws.com"]
    }
  }

  # The state bucket matches the project prefix: never change its settings or delete it
  statement {
    sid    = "DenyStateBucketChanges"
    effect = "Deny"

    actions = [
      "s3:Put*",
      "s3:Delete*"
    ]

    resources = [
      "arn:aws:s3:::${var.state_bucket_name}"
    ]
  }

  # Never read, write or delete any file except this pipeline's own state and lock
  statement {
    sid    = "DenyObjectAccessOutsideOwnState"
    effect = "Deny"

    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:DeleteObject"
    ]

    not_resources = [
      "arn:aws:s3:::${var.state_bucket_name}/${var.resources_state_key}",
      "arn:aws:s3:::${var.state_bucket_name}/${var.resources_state_key}.tflock"
    ]
  }

  # Never use public access lists or change the account-wide public access block
  statement {
    sid    = "DenyPublicAccessChanges"
    effect = "Deny"

    actions = [
      "s3:PutBucketAcl",
      "s3:PutObjectAcl",
      "s3:PutAccountPublicAccessBlock"
    ]

    resources = ["*"]
  }
}

resource "aws_iam_policy" "resources_boundary" {
  name        = "${var.project_name}-resources-boundary"
  description = "Maximum permissions for the service resource request pipeline"
  policy      = data.aws_iam_policy_document.resources_boundary.json

  tags = var.tags
}

# Resource request plan trust policy: GitHub Actions on pull requests and main
data "aws_iam_policy_document" "resources_plan_trust" {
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

# Resource request plan role
resource "aws_iam_role" "resources_plan" {
  name                 = "${var.project_name}-resources-plan-role"
  assume_role_policy   = data.aws_iam_policy_document.resources_plan_trust.json
  permissions_boundary = aws_iam_policy.resources_boundary.arn

  tags = var.tags
}

resource "aws_iam_role_policy" "resources_plan" {
  name   = "${var.project_name}-resources-plan-policy"
  role   = aws_iam_role.resources_plan.name
  policy = data.aws_iam_policy_document.resources_plan_permissions.json
}

# Resource request apply trust policy: only the protected "resources" environment
data "aws_iam_policy_document" "resources_apply_trust" {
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
      values   = ["repo:${var.github_repository}:environment:resources"]
    }
  }
}

# Resource request apply role
resource "aws_iam_role" "resources_apply" {
  name                 = "${var.project_name}-resources-apply-role"
  assume_role_policy   = data.aws_iam_policy_document.resources_apply_trust.json
  permissions_boundary = aws_iam_policy.resources_boundary.arn

  tags = var.tags
}

resource "aws_iam_role_policy" "resources_apply" {
  name   = "${var.project_name}-resources-apply-policy"
  role   = aws_iam_role.resources_apply.name
  policy = data.aws_iam_policy_document.resources_apply_permissions.json
}