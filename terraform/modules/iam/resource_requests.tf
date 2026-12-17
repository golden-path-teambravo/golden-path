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
}

# Permissions boundary for both resource request roles: the most they can ever do
data "aws_iam_policy_document" "resources_boundary" {
  source_policy_documents = [
    data.aws_iam_policy_document.resources_apply_permissions.json
  ]

  # No IAM changes at all, so the roles can never give themselves more access
  statement {
    sid       = "DenyIAM"
    effect    = "Deny"
    actions   = ["iam:*"]
    resources = ["*"]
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