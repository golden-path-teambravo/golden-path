# Independent Terraform plan permissions boundary
data "aws_iam_policy_document" "plan_boundary" {
  source_policy_documents = [
    data.aws_iam_policy_document.state_access.json
  ]

  statement {
    sid    = "ReadInfrastructure"
    effect = "Allow"

    actions = [
      "ec2:Describe*",
      "eks:Describe*",
      "eks:List*",
      "iam:GetRole",
      "iam:ListAttachedRolePolicies",
      "iam:ListRolePolicies",
      "iam:GetPolicy",
      "iam:GetPolicyVersion",
      "iam:GetRolePolicy"
    ]

    resources = ["*"]
  }

  # Restrict Auto Scaling read permissions
  statement {
    sid    = "ReadAutoScaling"
    effect = "Allow"

    actions = [
      "autoscaling:DescribeAutoScalingGroups",
      "autoscaling:DescribeTags"
    ]

    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = [var.aws_region]
    }
  }

  # Allow Terraform to read Linkly ECR repositories
  statement {
    sid    = "ReadECR"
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

  # Restrict worker queue reads to project queues
  statement {
    sid    = "ReadWorkerQueues"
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
}

resource "aws_iam_policy" "plan_boundary" {
  name        = "${var.project_name}-plan-boundary"
  description = "Maximum permissions for Terraform planning"
  policy      = data.aws_iam_policy_document.plan_boundary.json

  tags = var.tags
}

# Independent Terraform apply permissions boundary
data "aws_iam_policy_document" "foundation_boundary" {
  source_policy_documents = [
    data.aws_iam_policy_document.plan_boundary.json,
    data.aws_iam_policy_document.state_write.json
  ]

  statement {
    sid    = "ManageNetworking"
    effect = "Allow"

    actions = [
      "ec2:CreateVpc",
      "ec2:DeleteVpc",
      "ec2:ModifyVpcAttribute",
      "ec2:CreateSubnet",
      "ec2:DeleteSubnet",
      "ec2:ModifySubnetAttribute",
      "ec2:CreateInternetGateway",
      "ec2:DeleteInternetGateway",
      "ec2:AttachInternetGateway",
      "ec2:DetachInternetGateway",
      "ec2:CreateNatGateway",
      "ec2:DeleteNatGateway",
      "ec2:AllocateAddress",
      "ec2:ReleaseAddress",
      "ec2:CreateRouteTable",
      "ec2:DeleteRouteTable",
      "ec2:AssociateRouteTable",
      "ec2:DisassociateRouteTable",
      "ec2:CreateRoute",
      "ec2:DeleteRoute",
      "ec2:ReplaceRoute",
      "ec2:CreateTags",
      "ec2:DeleteTags",
      "ec2:CreateVpcEndpoint",
      "ec2:ModifyVpcEndpoint",
      "ec2:DeleteVpcEndpoints"
    ]

    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = [var.aws_region]
    }
  }

  # Restrict EKS worker launch template management permissions
  statement {
    sid    = "ManageLaunchTemplates"
    effect = "Allow"

    actions = [
      "ec2:CreateLaunchTemplate",
      "ec2:DeleteLaunchTemplate",
      "ec2:CreateLaunchTemplateVersion",
      "ec2:DeleteLaunchTemplateVersions",
      "ec2:ModifyLaunchTemplate"
    ]

    resources = [
      "arn:aws:ec2:${var.aws_region}:${data.aws_caller_identity.current.account_id}:launch-template/*"
    ]

    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = [var.aws_region]
    }
  }

  # Restrict instance launches to account launch templates
  statement {
    sid     = "RunWorkerInstances"
    effect  = "Allow"
    actions = ["ec2:RunInstances"]

    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = [var.aws_region]
    }

    condition {
      test     = "ArnLike"
      variable = "ec2:LaunchTemplate"
      values = [
        "arn:aws:ec2:${var.aws_region}:${data.aws_caller_identity.current.account_id}:launch-template/*"
      ]
    }
  }

  # Restrict Auto Scaling group tagging permissions
  statement {
    sid    = "ManageAutoScalingTags"
    effect = "Allow"

    actions = [
      "autoscaling:CreateOrUpdateTags",
      "autoscaling:DeleteTags"
    ]

    resources = [
      "arn:aws:autoscaling:${var.aws_region}:${data.aws_caller_identity.current.account_id}:autoScalingGroup:*:autoScalingGroupName/eks-*"
    ]

    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = [var.aws_region]
    }
  }

  statement {
    sid    = "ManageEKS"
    effect = "Allow"

    actions = [
      "eks:CreateCluster",
      "eks:DeleteCluster",
      "eks:UpdateClusterConfig",
      "eks:UpdateClusterVersion",
      "eks:CreateNodegroup",
      "eks:DeleteNodegroup",
      "eks:UpdateNodegroupConfig",
      "eks:UpdateNodegroupVersion",
      "eks:CreateAddon",
      "eks:UpdateAddon",
      "eks:DeleteAddon",
      "eks:CreatePodIdentityAssociation",
      "eks:UpdatePodIdentityAssociation",
      "eks:DeletePodIdentityAssociation",
      "eks:CreateAccessEntry",
      "eks:UpdateAccessEntry",
      "eks:DeleteAccessEntry",
      "eks:AssociateAccessPolicy",
      "eks:DisassociateAccessPolicy",
      "eks:TagResource",
      "eks:UntagResource"
    ]

    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = [var.aws_region]
    }
  }

  # Restrict worker queue management to project queues
  statement {
    sid    = "ManageWorkerQueues"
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
    sid     = "PassApprovedRoles"
    effect  = "Allow"
    actions = ["iam:PassRole"]

    resources = [
      aws_iam_role.eks_cluster.arn,
      aws_iam_role.eks_node.arn
    ]

    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["eks.amazonaws.com"]
    }
  }

  # Restrict CNI role passing to EKS and Pod Identity
  statement {
    sid     = "PassCNIRole"
    effect  = "Allow"
    actions = ["iam:PassRole"]

    resources = [
      aws_iam_role.vpc_cni.arn
    ]

    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values = [
        "eks.amazonaws.com",
        "pods.eks.amazonaws.com"
      ]
    }
  }

  # Restrict Pod Identity roles to being passed to EKS Pod Identity only
  statement {
    sid     = "PassPodIdentityRoles"
    effect  = "Allow"
    actions = ["iam:PassRole"]

    # The ExternalDNS role exists only once the project zone does.
    resources = concat([
      aws_iam_role.worker.arn,
      aws_iam_role.sqs_monitoring.arn,
      aws_iam_role.load_balancer_controller.arn
    ], aws_iam_role.external_dns[*].arn)

    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["pods.eks.amazonaws.com"]
    }
  }

  # Restrict creation of platform service-linked roles
  statement {
    sid     = "CreatePlatformServiceLinkedRoles"
    effect  = "Allow"
    actions = ["iam:CreateServiceLinkedRole"]

    resources = [
      "arn:aws:iam::${data.aws_caller_identity.current.account_id}:role/aws-service-role/eks.amazonaws.com/*",
      "arn:aws:iam::${data.aws_caller_identity.current.account_id}:role/aws-service-role/eks-nodegroup.amazonaws.com/*",
      "arn:aws:iam::${data.aws_caller_identity.current.account_id}:role/aws-service-role/ec2-nat-gateway.amazonaws.com/*"
    ]

    condition {
      test     = "StringEquals"
      variable = "iam:AWSServiceName"

      values = [
        "eks.amazonaws.com",
        "eks-nodegroup.amazonaws.com",
        "ec2-nat-gateway.amazonaws.com"
      ]
    }
  }

  # Allow Terraform to manage Linkly ECR repositories
  statement {
    sid    = "ManageECR"
    effect = "Allow"

    actions = [
      "ecr:CreateRepository",
      "ecr:DeleteRepository",
      "ecr:PutImageTagMutability",
      "ecr:PutLifecyclePolicy",
      "ecr:DeleteLifecyclePolicy",
      "ecr:TagResource",
      "ecr:UntagResource"
    ]

    resources = [
      "arn:aws:ecr:${var.aws_region}:${data.aws_caller_identity.current.account_id}:repository/${var.project_name}/*"
    ]
  }

  statement {
    sid    = "DenyIAMEscalation"
    effect = "Deny"

    actions = [
      "iam:CreateUser",
      "iam:CreateAccessKey",
      "iam:CreateRole",
      "iam:DeleteRole",
      "iam:AttachRolePolicy",
      "iam:DetachRolePolicy",
      "iam:PutRolePolicy",
      "iam:DeleteRolePolicy",
      "iam:UpdateAssumeRolePolicy",
      "iam:CreatePolicy",
      "iam:DeletePolicy",
      "iam:CreatePolicyVersion",
      "iam:DeletePolicyVersion",
      "iam:SetDefaultPolicyVersion",
      "iam:PutRolePermissionsBoundary",
      "iam:DeleteRolePermissionsBoundary"
    ]

    resources = ["*"]
  }

  statement {
    sid     = "DenyUnapprovedPassRole"
    effect  = "Deny"
    actions = ["iam:PassRole"]

    not_resources = concat([
      aws_iam_role.eks_cluster.arn,
      aws_iam_role.eks_node.arn,
      aws_iam_role.vpc_cni.arn,
      aws_iam_role.worker.arn,
      aws_iam_role.sqs_monitoring.arn,
      aws_iam_role.load_balancer_controller.arn
    ], aws_iam_role.external_dns[*].arn)
  }
}
locals {
  foundation_boundary_document = jsondecode(
    data.aws_iam_policy_document.foundation_boundary.json
  )
}

# Size limit: an IAM managed policy may be at most 6,144 characters. The
# statement IDs are removed below to fit. Measured on 2026-12-23 by the module
# tests (tests/pod_identity_roles.tftest.hcl), and equal to the live policy:
# 6,022 characters with the worker, SQS monitoring and load balancer controller
# roles, and 6,138 once the ExternalDNS role exists (project_domain set). That
# leaves 6 characters: no further role fits. Every Pod Identity role ARN
# appears twice (PassPodIdentityRoles and DenyUnapprovedPassRole), about 115
# characters per role. Before adding another passable role, restructure: for
# example, give Pod Identity roles their own IAM path and list that path once
# in each statement. Never remove a restriction to make room.
resource "aws_iam_policy" "foundation_boundary" {
  name        = "${var.project_name}-foundation-boundary"
  description = "Security guardrails for foundation automation"

  # Remove optional statement identifiers to stay within the IAM policy limit.
  policy = jsonencode(merge(local.foundation_boundary_document, {
    Statement = [
      for statement in local.foundation_boundary_document.Statement : {
        for key, value in statement : key => value if key != "Sid"
      }
    ]
  }))

  tags = var.tags
}
