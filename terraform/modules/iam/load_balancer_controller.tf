# AWS Load Balancer Controller (TEAMBRAVO-83)
#
# The controller runs in the aws-load-balancer-controller namespace and creates
# the single public NLB for Traefik. Its permissions start from the upstream
# v3.7.1 policy (docs/install/iam_policy.json) and are narrowed to what an NLB
# with TCP listeners and IP targets needs:
# - ALB-only actions are removed (Cognito, ACM, IAM server certificates, WAF,
#   Shield, listener rules and listener certificates).
# - Load balancers, listeners and target groups are limited to NLBs in this
#   account and region.
# - Every create, change and delete requires the elbv2.k8s.aws/cluster tag to be
#   this cluster's name, so the controller cannot touch other load balancers or
#   security groups.
# - Ingress rules can only be added to security groups that carry this cluster's
#   kubernetes.io/cluster tag (the EKS cluster security group used by the
#   workers) or the controller's own tag.
# Describe actions do not support resource-level permissions and stay on "*".
# See kubernetes/platform/README.md.

locals {
  lbc_cluster_name = "${var.project_name}-eks"
  lbc_namespace    = "aws-load-balancer-controller"
  lbc_account      = data.aws_caller_identity.current.account_id
  lbc_elb_arn      = "arn:aws:elasticloadbalancing:${var.aws_region}:${local.lbc_account}"
  lbc_sg_arn       = "arn:aws:ec2:${var.aws_region}:${local.lbc_account}:security-group/*"
  lbc_cluster_tag  = "elbv2.k8s.aws/cluster"
}

# Trust: EKS Pod Identity only, for the controller's service account in this cluster
data "aws_iam_policy_document" "load_balancer_controller_trust" {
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
      values   = [local.lbc_cluster_name]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/kubernetes-namespace"
      values   = [local.lbc_namespace]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/kubernetes-service-account"
      values   = ["aws-load-balancer-controller"]
    }
  }
}

resource "aws_iam_role" "load_balancer_controller" {
  name               = "${var.project_name}-aws-load-balancer-controller-role"
  assume_role_policy = data.aws_iam_policy_document.load_balancer_controller_trust.json
  tags               = var.tags
}

data "aws_iam_policy_document" "load_balancer_controller" {
  # Created once per account if it does not exist yet
  statement {
    sid       = "CreateELBServiceLinkedRole"
    effect    = "Allow"
    actions   = ["iam:CreateServiceLinkedRole"]
    resources = ["arn:aws:iam::${local.lbc_account}:role/aws-service-role/elasticloadbalancing.amazonaws.com/*"]

    condition {
      test     = "StringEquals"
      variable = "iam:AWSServiceName"
      values   = ["elasticloadbalancing.amazonaws.com"]
    }
  }

  # Read-only discovery (no resource-level permissions in AWS)
  statement {
    sid    = "Describe"
    effect = "Allow"

    actions = [
      "ec2:DescribeAccountAttributes",
      "ec2:DescribeAddresses",
      "ec2:DescribeAvailabilityZones",
      "ec2:DescribeInternetGateways",
      "ec2:DescribeVpcs",
      "ec2:DescribeVpcPeeringConnections",
      "ec2:DescribeSubnets",
      "ec2:DescribeSecurityGroups",
      "ec2:DescribeInstances",
      "ec2:DescribeNetworkInterfaces",
      "ec2:DescribeTags",
      "ec2:DescribeRouteTables",
      "ec2:DescribeIpamPools",
      "ec2:DescribeCoipPools",
      "ec2:GetCoipPoolUsage",
      "ec2:GetSecurityGroupsForVpc",
      "ec2:ValidateSecurityGroupQuotasForInterface",
      "elasticloadbalancing:DescribeLoadBalancers",
      "elasticloadbalancing:DescribeLoadBalancerAttributes",
      "elasticloadbalancing:DescribeListeners",
      "elasticloadbalancing:DescribeListenerAttributes",
      "elasticloadbalancing:DescribeListenerCertificates",
      "elasticloadbalancing:DescribeSSLPolicies",
      "elasticloadbalancing:DescribeRules",
      "elasticloadbalancing:DescribeTargetGroups",
      "elasticloadbalancing:DescribeTargetGroupAttributes",
      "elasticloadbalancing:DescribeTargetHealth",
      "elasticloadbalancing:DescribeTags",
      "elasticloadbalancing:DescribeTrustStores",
      "elasticloadbalancing:DescribeCapacityReservation"
    ]

    resources = ["*"]
  }

  # Rules that let the NLB reach the pods, on the cluster security group only
  statement {
    sid    = "ClusterSecurityGroupRules"
    effect = "Allow"

    actions = [
      "ec2:AuthorizeSecurityGroupIngress",
      "ec2:RevokeSecurityGroupIngress"
    ]

    resources = [local.lbc_sg_arn]

    condition {
      test     = "Null"
      variable = "aws:ResourceTag/kubernetes.io/cluster/${local.lbc_cluster_name}"
      values   = ["false"]
    }
  }

  # The controller's own security groups (NLB frontend and shared backend).
  # EC2 authorises CreateSecurityGroup twice: once for the VPC the group is
  # created in, and once for the new group. Request tags are only present when
  # the new group is checked, so a request-tag condition on the VPC can never
  # match. The two resources therefore have separate statements. Both must
  # allow the call, so every new group still needs this cluster's tag.
  statement {
    sid       = "CreateSecurityGroupInVpc"
    effect    = "Allow"
    actions   = ["ec2:CreateSecurityGroup"]
    resources = ["arn:aws:ec2:${var.aws_region}:${local.lbc_account}:vpc/*"]
  }

  statement {
    sid       = "CreateSecurityGroup"
    effect    = "Allow"
    actions   = ["ec2:CreateSecurityGroup"]
    resources = [local.lbc_sg_arn]

    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/${local.lbc_cluster_tag}"
      values   = [local.lbc_cluster_name]
    }
  }

  statement {
    sid       = "TagNewSecurityGroup"
    effect    = "Allow"
    actions   = ["ec2:CreateTags"]
    resources = [local.lbc_sg_arn]

    condition {
      test     = "StringEquals"
      variable = "ec2:CreateAction"
      values   = ["CreateSecurityGroup"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/${local.lbc_cluster_tag}"
      values   = [local.lbc_cluster_name]
    }
  }

  statement {
    sid       = "TagOwnSecurityGroups"
    effect    = "Allow"
    actions   = ["ec2:CreateTags", "ec2:DeleteTags"]
    resources = [local.lbc_sg_arn]

    condition {
      test     = "Null"
      variable = "aws:RequestTag/${local.lbc_cluster_tag}"
      values   = ["true"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/${local.lbc_cluster_tag}"
      values   = [local.lbc_cluster_name]
    }
  }

  statement {
    sid    = "ManageOwnSecurityGroups"
    effect = "Allow"

    actions = [
      "ec2:AuthorizeSecurityGroupIngress",
      "ec2:RevokeSecurityGroupIngress",
      "ec2:DeleteSecurityGroup"
    ]

    resources = [local.lbc_sg_arn]

    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/${local.lbc_cluster_tag}"
      values   = [local.lbc_cluster_name]
    }
  }

  # Network load balancers and target groups, tagged for this cluster
  statement {
    sid    = "CreateNLBAndTargetGroups"
    effect = "Allow"

    actions = [
      "elasticloadbalancing:CreateLoadBalancer",
      "elasticloadbalancing:CreateTargetGroup"
    ]

    resources = [
      "${local.lbc_elb_arn}:loadbalancer/net/*/*",
      "${local.lbc_elb_arn}:targetgroup/*/*"
    ]

    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/${local.lbc_cluster_tag}"
      values   = [local.lbc_cluster_name]
    }
  }

  statement {
    sid     = "TagOnCreate"
    effect  = "Allow"
    actions = ["elasticloadbalancing:AddTags"]

    resources = [
      "${local.lbc_elb_arn}:loadbalancer/net/*/*",
      "${local.lbc_elb_arn}:targetgroup/*/*"
    ]

    condition {
      test     = "StringEquals"
      variable = "elasticloadbalancing:CreateAction"
      values   = ["CreateTargetGroup", "CreateLoadBalancer"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/${local.lbc_cluster_tag}"
      values   = [local.lbc_cluster_name]
    }
  }

  statement {
    sid     = "TagOwnLoadBalancers"
    effect  = "Allow"
    actions = ["elasticloadbalancing:AddTags", "elasticloadbalancing:RemoveTags"]

    resources = [
      "${local.lbc_elb_arn}:loadbalancer/net/*/*",
      "${local.lbc_elb_arn}:targetgroup/*/*"
    ]

    condition {
      test     = "Null"
      variable = "aws:RequestTag/${local.lbc_cluster_tag}"
      values   = ["true"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/${local.lbc_cluster_tag}"
      values   = [local.lbc_cluster_name]
    }
  }

  # Listeners carry no cluster tag of their own; they are limited to NLBs
  statement {
    sid    = "ManageNLBListeners"
    effect = "Allow"

    actions = [
      "elasticloadbalancing:CreateListener",
      "elasticloadbalancing:DeleteListener",
      "elasticloadbalancing:ModifyListener",
      "elasticloadbalancing:ModifyListenerAttributes"
    ]

    resources = [
      "${local.lbc_elb_arn}:loadbalancer/net/*/*",
      "${local.lbc_elb_arn}:listener/net/*/*/*"
    ]
  }

  # Listener tags only: tagging a load balancer stays behind the cluster tag
  statement {
    sid       = "TagNLBListeners"
    effect    = "Allow"
    actions   = ["elasticloadbalancing:AddTags", "elasticloadbalancing:RemoveTags"]
    resources = ["${local.lbc_elb_arn}:listener/net/*/*/*"]
  }

  statement {
    sid    = "ManageOwnLoadBalancers"
    effect = "Allow"

    actions = [
      "elasticloadbalancing:ModifyLoadBalancerAttributes",
      "elasticloadbalancing:SetIpAddressType",
      "elasticloadbalancing:SetSecurityGroups",
      "elasticloadbalancing:SetSubnets",
      "elasticloadbalancing:DeleteLoadBalancer",
      "elasticloadbalancing:ModifyTargetGroup",
      "elasticloadbalancing:ModifyTargetGroupAttributes",
      "elasticloadbalancing:DeleteTargetGroup",
      "elasticloadbalancing:ModifyCapacityReservation",
      "elasticloadbalancing:ModifyIpPools",
      "elasticloadbalancing:RegisterTargets",
      "elasticloadbalancing:DeregisterTargets"
    ]

    resources = [
      "${local.lbc_elb_arn}:loadbalancer/net/*/*",
      "${local.lbc_elb_arn}:targetgroup/*/*"
    ]

    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/${local.lbc_cluster_tag}"
      values   = [local.lbc_cluster_name]
    }
  }
}

resource "aws_iam_role_policy" "load_balancer_controller" {
  name   = "${var.project_name}-aws-load-balancer-controller"
  role   = aws_iam_role.load_balancer_controller.id
  policy = data.aws_iam_policy_document.load_balancer_controller.json
}
