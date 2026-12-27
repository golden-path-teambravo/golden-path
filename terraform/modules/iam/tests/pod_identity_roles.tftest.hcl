# Offline checks for the Pod Identity roles and the PassRole guardrails.
# The real AWS provider renders the policy documents; no AWS API is called:
# credentials are fake, account lookups are skipped and every managed resource
# is overridden, so `apply` only evaluates the documents. Data sources that
# refer to roles are read at apply time, which is why the runs use apply. Run from terraform/modules/iam:
#   terraform init -backend=false && terraform test

provider "aws" {
  region                      = "eu-west-2"
  access_key                  = "offline-test"
  secret_key                  = "offline-test"
  skip_credentials_validation = true
  skip_requesting_account_id  = true
  skip_metadata_api_check     = true
  skip_region_validation      = true
}

variables {
  project_name        = "linkly"
  github_repository   = "golden-path-teambravo@363236741/golden-path@1477074510"
  aws_region          = "eu-west-2"
  state_bucket_name   = "linkly-tfstate-111122223333-eu-west-2"
  platform_state_key  = "platform/terraform.tfstate"
  resources_state_key = "resources/terraform.tfstate"

  tags = {
    team        = "platform"
    service     = "iam"
    environment = "shared"
    cost-centre = "platform"
  }

  # Pod Identity roles that may be passed to EKS Pod Identity
  expected_pod_identity_roles = [
    "arn:aws:iam::111122223333:role/linkly-hello-worker-role",
    "arn:aws:iam::111122223333:role/linkly-sqs-monitoring-role",
    "arn:aws:iam::111122223333:role/linkly-aws-load-balancer-controller-role",
  ]

  # Every role the apply role may pass, to any service
  expected_passable_roles = [
    "arn:aws:iam::111122223333:role/linkly-eks-cluster-role",
    "arn:aws:iam::111122223333:role/linkly-eks-node-role",
    "arn:aws:iam::111122223333:role/linkly-vpc-cni-role",
    "arn:aws:iam::111122223333:role/linkly-hello-worker-role",
    "arn:aws:iam::111122223333:role/linkly-sqs-monitoring-role",
    "arn:aws:iam::111122223333:role/linkly-aws-load-balancer-controller-role",
  ]
}

override_data {
  target = data.aws_caller_identity.current
  values = { account_id = "111122223333" }
}

override_resource {
  target = aws_iam_openid_connect_provider.github
  values = { arn = "arn:aws:iam::111122223333:oidc-provider/token.actions.githubusercontent.com" }
}

override_resource {
  target = aws_iam_role.eks_cluster
  values = { arn = "arn:aws:iam::111122223333:role/linkly-eks-cluster-role" }
}

override_resource {
  target = aws_iam_role.eks_node
  values = { arn = "arn:aws:iam::111122223333:role/linkly-eks-node-role" }
}

override_resource {
  target = aws_iam_role.vpc_cni
  values = { arn = "arn:aws:iam::111122223333:role/linkly-vpc-cni-role" }
}

override_resource {
  target = aws_iam_role.worker
  values = { arn = "arn:aws:iam::111122223333:role/linkly-hello-worker-role" }
}

override_resource {
  target = aws_iam_role.load_balancer_controller
  values = { arn = "arn:aws:iam::111122223333:role/linkly-aws-load-balancer-controller-role" }
}

override_resource {
  target = aws_iam_role.terraform_plan
  values = { arn = "arn:aws:iam::111122223333:role/linkly-terraform-plan-role" }
}

override_resource {
  target = aws_iam_role.terraform_apply
  values = { arn = "arn:aws:iam::111122223333:role/linkly-terraform-apply-role" }
}

override_resource {
  target = aws_iam_role.resources_plan
  values = { arn = "arn:aws:iam::111122223333:role/linkly-resources-plan-role" }
}

override_resource {
  target = aws_iam_role.resources_apply
  values = { arn = "arn:aws:iam::111122223333:role/linkly-resources-apply-role" }
}

override_resource {
  target = aws_iam_policy.foundation_boundary
  values = { arn = "arn:aws:iam::111122223333:policy/linkly-foundation-boundary" }
}

override_resource {
  target = aws_iam_policy.plan_boundary
  values = { arn = "arn:aws:iam::111122223333:policy/linkly-plan-boundary" }
}

override_resource {
  target = aws_iam_policy.resources_boundary
  values = { arn = "arn:aws:iam::111122223333:policy/linkly-resources-boundary" }
}

override_resource {
  target = aws_iam_policy.service_boundary
  values = { arn = "arn:aws:iam::111122223333:policy/linkly-svc-boundary" }
}

override_resource {
  target = aws_iam_policy.ecr_publish_boundary
  values = { arn = "arn:aws:iam::111122223333:policy/linkly-ecr-publish-boundary" }
}

# Resources without computed values the checks need: overridden so that
# nothing is sent to AWS when the run block applies
override_resource {
  target = aws_iam_role_policy.terraform_plan
}

override_resource {
  target = aws_iam_role_policy.terraform_apply
}

override_resource {
  target = aws_iam_role_policy.resources_plan
}

override_resource {
  target = aws_iam_role_policy.resources_apply
}

override_resource {
  target = aws_iam_role_policy.worker_queue
}

override_resource {
  target = aws_iam_role_policy.load_balancer_controller
}

override_resource {
  target = aws_iam_role.external_dns
  values = { arn = "arn:aws:iam::111122223333:role/linkly-external-dns-role" }
}

override_resource {
  target = aws_iam_role_policy.external_dns
}

override_resource {
  target = aws_iam_role_policy_attachment.eks_cluster
}

override_resource {
  target = aws_iam_role_policy_attachment.eks_worker_node
}

override_resource {
  target = aws_iam_role_policy_attachment.eks_node_ecr
}

override_resource {
  target = aws_iam_role_policy_attachment.vpc_cni
}

override_resource {
  target = aws_iam_role.slack_webhook_reader
  values = {
    arn = "arn:aws:iam::111122223333:role/linkly-slack-webhook-reader-role"
  }
}

override_resource {
  target = aws_iam_role_policy.slack_webhook_reader
}

run "foundation_boundary" {
  command = apply

  # IAM limit for a customer managed policy, whitespace excluded
  assert {
    condition     = length(aws_iam_policy.foundation_boundary.policy) <= 6144
    error_message = "The foundation boundary is ${length(aws_iam_policy.foundation_boundary.policy)} characters, over the 6,144 IAM limit."
  }

  assert {
    condition = toset(flatten([
      for s in jsondecode(aws_iam_policy.foundation_boundary.policy).Statement : flatten([s.Resource])
      if s.Effect == "Allow" && contains(flatten([s.Action]), "iam:PassRole")
    ])) == toset(var.expected_passable_roles)
    error_message = "The boundary allows PassRole on roles other than the approved list."
  }

  assert {
    condition = alltrue([
      for s in jsondecode(aws_iam_policy.foundation_boundary.policy).Statement :
      can(s.Condition.StringEquals["iam:PassedToService"])
      if s.Effect == "Allow" && contains(flatten([s.Action]), "iam:PassRole")
    ])
    error_message = "Every PassRole allowance in the boundary must name the receiving service."
  }

  # Pod Identity roles may be passed to pods.eks.amazonaws.com and nothing else
  assert {
    condition = toset(flatten([
      for s in jsondecode(aws_iam_policy.foundation_boundary.policy).Statement : flatten([s.Resource])
      if s.Effect == "Allow" && contains(flatten([s.Action]), "iam:PassRole") &&
      toset(flatten([try(s.Condition.StringEquals["iam:PassedToService"], [])])) == toset(["pods.eks.amazonaws.com"])
    ])) == toset(var.expected_pod_identity_roles)
    error_message = "Only the approved Pod Identity roles may be passed to pods.eks.amazonaws.com alone."
  }

  assert {
    condition = anytrue([
      for s in jsondecode(aws_iam_policy.foundation_boundary.policy).Statement :
      s.Effect == "Deny" && contains(flatten([s.Action]), "iam:PassRole") &&
      toset(flatten([try(s.NotResource, [])])) == toset(var.expected_passable_roles)
    ])
    error_message = "The boundary must deny PassRole on every role outside the approved list."
  }

  assert {
    condition = length(setintersection(toset(var.expected_pod_identity_roles), toset(flatten([
      for s in jsondecode(aws_iam_policy.foundation_boundary.policy).Statement : flatten([s.Resource])
      if s.Effect == "Allow" && contains(flatten([s.Action]), "iam:PassRole") &&
      toset(flatten([try(s.Condition.StringEquals["iam:PassedToService"], [])])) != toset(["pods.eks.amazonaws.com"])
    ])))) == 0
    error_message = "The boundary must not let Pod Identity roles be passed to any other service."
  }
}

run "terraform_apply_policy" {
  command = apply

  assert {
    condition = toset(flatten([
      for s in jsondecode(aws_iam_role_policy.terraform_apply.policy).Statement : flatten([s.Resource])
      if s.Effect == "Allow" && contains(flatten([s.Action]), "iam:PassRole")
    ])) == toset(var.expected_passable_roles)
    error_message = "The apply policy allows PassRole on roles other than the approved list."
  }

  assert {
    condition = toset(flatten([
      for s in jsondecode(aws_iam_role_policy.terraform_apply.policy).Statement : flatten([s.Resource])
      if s.Effect == "Allow" && contains(flatten([s.Action]), "iam:PassRole") &&
      toset(flatten([try(s.Condition.StringEquals["iam:PassedToService"], [])])) == toset(["pods.eks.amazonaws.com"])
    ])) == toset(var.expected_pod_identity_roles)
    error_message = "The apply policy must pass Pod Identity roles to pods.eks.amazonaws.com only."
  }

  assert {
    condition = length(setintersection(toset(var.expected_pod_identity_roles), toset(flatten([
      for s in jsondecode(aws_iam_role_policy.terraform_apply.policy).Statement : flatten([s.Resource])
      if s.Effect == "Allow" && contains(flatten([s.Action]), "iam:PassRole") &&
      toset(flatten([try(s.Condition.StringEquals["iam:PassedToService"], [])])) != toset(["pods.eks.amazonaws.com"])
    ])))) == 0
    error_message = "The apply policy must not let Pod Identity roles be passed to any other service."
  }
}

run "load_balancer_controller_role" {
  command = apply

  assert {
    condition = (
      jsondecode(aws_iam_role.load_balancer_controller.assume_role_policy).Statement[0].Principal.Service == "pods.eks.amazonaws.com" &&
      jsondecode(aws_iam_role.load_balancer_controller.assume_role_policy).Statement[0].Condition.StringEquals["aws:RequestTag/kubernetes-namespace"] == "aws-load-balancer-controller" &&
      jsondecode(aws_iam_role.load_balancer_controller.assume_role_policy).Statement[0].Condition.StringEquals["aws:RequestTag/kubernetes-service-account"] == "aws-load-balancer-controller" &&
      jsondecode(aws_iam_role.load_balancer_controller.assume_role_policy).Statement[0].Condition.StringEquals["aws:RequestTag/eks-cluster-name"] == "linkly-eks"
    )
    error_message = "The controller role must trust only Pod Identity for its own service account in linkly-eks."
  }

  # Inline role policy limit
  assert {
    condition     = length(aws_iam_role_policy.load_balancer_controller.policy) <= 10240
    error_message = "The controller policy is over the 10,240-character inline policy limit."
  }

  # No wildcard actions and no ALB-only services
  assert {
    condition = alltrue(flatten([
      for s in jsondecode(aws_iam_role_policy.load_balancer_controller.policy).Statement : [
        for a in flatten([s.Action]) :
        !strcontains(a, "*") && !contains(["wafv2", "waf-regional", "shield", "acm", "cognito-idp"], split(":", a)[0])
      ]
    ]))
    error_message = "The controller policy must not use wildcard actions or ALB-only services."
  }

  # Only read-only actions may apply to every resource
  assert {
    condition = alltrue([
      for s in jsondecode(aws_iam_role_policy.load_balancer_controller.policy).Statement :
      alltrue([for a in flatten([s.Action]) : can(regex(":(Describe|Get|Validate)", a))])
      if contains(flatten([s.Resource]), "*")
    ])
    error_message = "Only Describe, Get and Validate actions may use Resource \"*\"."
  }

  # Deleting load balancers, target groups and security groups needs this cluster's tag
  assert {
    condition = alltrue([
      for s in jsondecode(aws_iam_role_policy.load_balancer_controller.policy).Statement :
      try(s.Condition.StringEquals["aws:ResourceTag/elbv2.k8s.aws/cluster"], "") == "linkly-eks"
      if length(setintersection(toset(flatten([s.Action])), toset([
        "elasticloadbalancing:DeleteLoadBalancer",
        "elasticloadbalancing:DeleteTargetGroup",
        "ec2:DeleteSecurityGroup",
      ]))) > 0
    ])
    error_message = "Delete actions must be limited to resources tagged for linkly-eks."
  }

  # EC2 authorises CreateSecurityGroup against the VPC and against the new
  # group. Request tags exist only for the group, so the VPC needs a statement
  # without any aws:RequestTag condition, limited to VPCs in this account and
  # region.
  assert {
    condition = length([
      for s in jsondecode(aws_iam_role_policy.load_balancer_controller.policy).Statement : s
      if contains(flatten([s.Action]), "ec2:CreateSecurityGroup") &&
      length(flatten([s.Resource])) == 1 &&
      flatten([s.Resource])[0] == "arn:aws:ec2:eu-west-2:111122223333:vpc/*" &&
      length([
        for k in flatten([for op, m in try(s.Condition, {}) : keys(m)]) : k
        if startswith(k, "aws:RequestTag/")
      ]) == 0
    ]) == 1
    error_message = "CreateSecurityGroup must be allowed on this account's eu-west-2 VPCs without a request-tag condition."
  }

  # A request-tag condition on CreateSecurityGroup may only cover security
  # groups: on a VPC it can never match (the TEAMBRAVO-83 deployment failure).
  assert {
    condition = alltrue([
      for s in jsondecode(aws_iam_role_policy.load_balancer_controller.policy).Statement :
      alltrue([
        for r in flatten([s.Resource]) : r == "arn:aws:ec2:eu-west-2:111122223333:security-group/*"
      ])
      if contains(flatten([s.Action]), "ec2:CreateSecurityGroup") && length([
        for k in flatten([for op, m in try(s.Condition, {}) : keys(m)]) : k
        if startswith(k, "aws:RequestTag/")
      ]) > 0
    ])
    error_message = "A request-tag condition on CreateSecurityGroup must apply to security groups only, never to a VPC."
  }

  # Every new security group must carry this cluster's tag
  assert {
    condition = length([
      for s in jsondecode(aws_iam_role_policy.load_balancer_controller.policy).Statement : s
      if contains(flatten([s.Action]), "ec2:CreateSecurityGroup") &&
      anytrue([for r in flatten([s.Resource]) : strcontains(r, ":security-group/")])
      ]) > 0 && alltrue([
      for s in jsondecode(aws_iam_role_policy.load_balancer_controller.policy).Statement :
      try(s.Condition.StringEquals["aws:RequestTag/elbv2.k8s.aws/cluster"], "") == "linkly-eks"
      if contains(flatten([s.Action]), "ec2:CreateSecurityGroup") &&
      anytrue([for r in flatten([s.Resource]) : r == "*" || strcontains(r, ":security-group/")])
    ])
    error_message = "Creating a security group must require the elbv2.k8s.aws/cluster tag set to linkly-eks."
  }

  # The VPC grant is for CreateSecurityGroup only
  assert {
    condition = alltrue([
      for s in jsondecode(aws_iam_role_policy.load_balancer_controller.policy).Statement :
      length(flatten([s.Action])) == 1 && flatten([s.Action])[0] == "ec2:CreateSecurityGroup"
      if anytrue([for r in flatten([s.Resource]) : strcontains(r, ":vpc/")])
    ])
    error_message = "Statements on VPC resources may only allow ec2:CreateSecurityGroup."
  }
}

override_resource {
  target = aws_iam_role.sqs_monitoring
  values = { arn = "arn:aws:iam::111122223333:role/linkly-sqs-monitoring-role" }
}

override_resource {
  target = aws_iam_role_policy.sqs_monitoring
}

override_resource {
  target = aws_iam_role.ecr_image_reader
  values = { arn = "arn:aws:iam::111122223333:role/linkly-ecr-image-reader" }
}

override_resource {
  target = aws_iam_role_policy.ecr_image_reader
}

# No project zone: no ExternalDNS role (the runs above also check that it is not passable)
run "external_dns_absent_without_zone" {
  command = apply

  assert {
    condition     = length(aws_iam_role.external_dns) == 0 && output.external_dns_role_arn == null
    error_message = "No ExternalDNS role may exist before the project zone."
  }
}

# With the project zone (TEAMBRAVO-85)
run "external_dns_role" {
  command = apply

  variables {
    external_dns_zone = {
      arn    = "arn:aws:route53:::hostedzone/Z0123456789ABCDEFGHIJ"
      domain = "linkly.test"
    }
    expected_pod_identity_roles = [
      "arn:aws:iam::111122223333:role/linkly-hello-worker-role",
      "arn:aws:iam::111122223333:role/linkly-sqs-monitoring-role",
      "arn:aws:iam::111122223333:role/linkly-aws-load-balancer-controller-role",
      "arn:aws:iam::111122223333:role/linkly-external-dns-role",
    ]
    expected_passable_roles = [
      "arn:aws:iam::111122223333:role/linkly-eks-cluster-role",
      "arn:aws:iam::111122223333:role/linkly-eks-node-role",
      "arn:aws:iam::111122223333:role/linkly-vpc-cni-role",
      "arn:aws:iam::111122223333:role/linkly-hello-worker-role",
      "arn:aws:iam::111122223333:role/linkly-sqs-monitoring-role",
      "arn:aws:iam::111122223333:role/linkly-aws-load-balancer-controller-role",
      "arn:aws:iam::111122223333:role/linkly-external-dns-role",
    ]
  }

  assert {
    condition     = length(aws_iam_policy.foundation_boundary.policy) <= 6144
    error_message = "With the ExternalDNS role the foundation boundary is ${length(aws_iam_policy.foundation_boundary.policy)} characters, over the 6,144 IAM limit."
  }

  # The same PassRole rules as above, now with three Pod Identity roles
  assert {
    condition = toset(flatten([
      for s in jsondecode(aws_iam_policy.foundation_boundary.policy).Statement : flatten([s.Resource])
      if s.Effect == "Allow" && contains(flatten([s.Action]), "iam:PassRole") &&
      toset(flatten([try(s.Condition.StringEquals["iam:PassedToService"], [])])) == toset(["pods.eks.amazonaws.com"])
    ])) == toset(var.expected_pod_identity_roles)
    error_message = "The boundary must let the ExternalDNS role be passed to EKS Pod Identity only."
  }
  assert {
    condition = anytrue([
      for s in jsondecode(aws_iam_policy.foundation_boundary.policy).Statement :
      s.Effect == "Deny" && contains(flatten([s.Action]), "iam:PassRole") &&
      toset(flatten([try(s.NotResource, [])])) == toset(var.expected_passable_roles)
    ])
    error_message = "The boundary deny list must match the approved roles."
  }
  assert {
    condition = toset(flatten([
      for s in jsondecode(aws_iam_role_policy.terraform_apply.policy).Statement : flatten([s.Resource])
      if s.Effect == "Allow" && contains(flatten([s.Action]), "iam:PassRole")
    ])) == toset(var.expected_passable_roles)
    error_message = "The apply policy PassRole list must match the approved roles."
  }

  assert {
    condition = (
      jsondecode(aws_iam_role.external_dns[0].assume_role_policy).Statement[0].Principal.Service == "pods.eks.amazonaws.com" &&
      jsondecode(aws_iam_role.external_dns[0].assume_role_policy).Statement[0].Condition.StringEquals["aws:RequestTag/kubernetes-namespace"] == "external-dns" &&
      jsondecode(aws_iam_role.external_dns[0].assume_role_policy).Statement[0].Condition.StringEquals["aws:RequestTag/kubernetes-service-account"] == "external-dns" &&
      jsondecode(aws_iam_role.external_dns[0].assume_role_policy).Statement[0].Condition.StringEquals["aws:RequestTag/eks-cluster-name"] == "linkly-eks"
    )
    error_message = "The ExternalDNS role must trust only Pod Identity for external-dns/external-dns in linkly-eks."
  }

  # Exactly three actions: the Route 53 calls ExternalDNS v0.24.0 makes
  assert {
    condition = toset(flatten([
      for s in jsondecode(aws_iam_role_policy.external_dns[0].policy).Statement : flatten([s.Action])
    ])) == toset(["route53:ListHostedZones", "route53:ListResourceRecordSets", "route53:ChangeResourceRecordSets"])
    error_message = "The ExternalDNS policy must grant exactly ListHostedZones, ListResourceRecordSets and ChangeResourceRecordSets."
  }

  # Only ListHostedZones (no resource-level support) may use "*"; nothing uses a wildcard zone
  assert {
    condition = alltrue([
      for s in jsondecode(aws_iam_role_policy.external_dns[0].policy).Statement :
      flatten([s.Action]) == ["route53:ListHostedZones"] ? flatten([s.Resource]) == ["*"] :
      flatten([s.Resource]) == ["arn:aws:route53:::hostedzone/Z0123456789ABCDEFGHIJ"]
    ])
    error_message = "Record actions must be limited to the exact project zone ARN."
  }

  assert {
    condition = alltrue([
      for s in jsondecode(aws_iam_role_policy.external_dns[0].policy).Statement :
      toset(flatten([s.Condition["ForAllValues:StringEquals"]["route53:ChangeResourceRecordSetsRecordTypes"]])) == toset(["A", "AAAA", "TXT"]) &&
      flatten([s.Condition["ForAllValues:StringLike"]["route53:ChangeResourceRecordSetsNormalizedRecordNames"]]) == ["*.linkly.test"] &&
      s.Condition["Null"]["route53:ChangeResourceRecordSetsRecordTypes"] == "false" &&
      s.Condition["Null"]["route53:ChangeResourceRecordSetsNormalizedRecordNames"] == "false"
      if contains(flatten([s.Action]), "route53:ChangeResourceRecordSets")
    ])
    error_message = "Record changes must be limited to A, AAAA and TXT records inside the project domain."
  }
}

run "external_dns_rejects_wildcard_zone" {
  command = plan

  variables {
    external_dns_zone = {
      arn    = "arn:aws:route53:::hostedzone/*"
      domain = "linkly.test"
    }
  }

  expect_failures = [var.external_dns_zone]
}

# The domain is used as the record-name condition, so a wildcard or a
# non-normalised name (uppercase, trailing dot) would widen or break it.
run "external_dns_rejects_wildcard_domain" {
  command = plan

  variables {
    external_dns_zone = {
      arn    = "arn:aws:route53:::hostedzone/Z0123456789ABCDEFGHIJ"
      domain = "*.linkly.test"
    }
  }

  expect_failures = [var.external_dns_zone]
}

run "external_dns_rejects_unnormalised_domain" {
  command = plan

  variables {
    external_dns_zone = {
      arn    = "arn:aws:route53:::hostedzone/Z0123456789ABCDEFGHIJ"
      domain = "Linkly.test."
    }
  }

  expect_failures = [var.external_dns_zone]
}

# Service role boundary (TEAMBRAVO-117): the access test may list and delete
# object versions only under its own prefix, and never in the state bucket
run "service_boundary_access_test_cleanup" {
  command = apply

  assert {
    condition = [
      for s in jsondecode(aws_iam_policy.service_boundary.policy).Statement : flatten([s.Resource])
      if try(s.Sid, "") == "CleanUpAccessTestVersions" && s.Effect == "Allow" &&
      flatten([s.Action]) == ["s3:DeleteObjectVersion"] && !can(s.Condition)
    ] == [["arn:aws:s3:::linkly-*/_linkly-access-test/*"]]
    error_message = "DeleteObjectVersion must be allowed on linkly-*/_linkly-access-test/* only."
  }

  assert {
    condition = [
      for s in jsondecode(aws_iam_policy.service_boundary.policy).Statement : flatten([s.Resource])
      if try(s.Sid, "") == "ListAccessTestVersions" && s.Effect == "Allow" &&
      flatten([s.Action]) == ["s3:ListBucketVersions"] &&
      keys(s.Condition) == ["StringLike"] && keys(s.Condition.StringLike) == ["s3:prefix"] &&
      flatten([s.Condition.StringLike["s3:prefix"]]) == ["_linkly-access-test/*"]
    ] == [["arn:aws:s3:::linkly-*"]]
    error_message = "ListBucketVersions must be allowed on linkly-* buckets only with s3:prefix _linkly-access-test/*."
  }

  # No other statement grants version actions or any S3 wildcard
  assert {
    condition = alltrue(flatten([
      for s in jsondecode(aws_iam_policy.service_boundary.policy).Statement : [
        for a in flatten([s.Action]) :
        !strcontains(a, "*") && (!contains(["s3:DeleteObjectVersion", "s3:ListBucketVersions"], a) ||
        contains(["CleanUpAccessTestVersions", "ListAccessTestVersions"], try(s.Sid, "")))
      ] if s.Effect == "Allow"
    ]))
    error_message = "Only the two access-test statements may allow S3 version actions, and no Allow may use a wildcard action."
  }

  # Application objects keep exactly the permissions they had
  assert {
    condition = jsonencode([
      for s in jsondecode(aws_iam_policy.service_boundary.policy).Statement : [sort(flatten([s.Action])), flatten([s.Resource])]
      if try(s.Sid, "") == "UseServiceObjects"
    ]) == jsonencode([[["s3:DeleteObject", "s3:GetObject", "s3:PutObject"], ["arn:aws:s3:::linkly-*/*"]]])
    error_message = "The application object permissions must not change."
  }

  assert {
    condition = anytrue([
      for s in jsondecode(aws_iam_policy.service_boundary.policy).Statement :
      s.Effect == "Deny" && flatten([s.Action]) == ["s3:*"] &&
      toset(flatten([s.Resource])) == toset([
        "arn:aws:s3:::linkly-tfstate-111122223333-eu-west-2",
        "arn:aws:s3:::linkly-tfstate-111122223333-eu-west-2/*",
      ])
    ])
    error_message = "The boundary must still deny every S3 action on the state bucket."
  }
}

run "slack_webhook_reader_disabled" {
  command = plan

  assert {
    condition = (
      length(aws_iam_role.slack_webhook_reader) == 0 &&
      length(aws_iam_role_policy.slack_webhook_reader) == 0 &&
      output.slack_webhook_reader_role_arn == null
    )

    error_message = "No Slack webhook reader may exist without configuration."
  }
}

run "slack_webhook_reader_role" {
  command = apply

  variables {
    slack_webhook_reader = {
      secret_arn    = "arn:aws:secretsmanager:eu-west-2:111122223333:secret:linkly/monitoring/slack-webhooks-AbCdEf"
      principal_arn = "arn:aws:iam::111122223333:role/AccountFullAccessRole"
    }
  }

  assert {
    condition = (
      aws_iam_role.slack_webhook_reader[0].name ==
      "linkly-slack-webhook-reader-role"
    )

    error_message = "The Slack webhook reader role name is incorrect."
  }

  assert {
    condition = (
      length(jsondecode(aws_iam_role.slack_webhook_reader[0].assume_role_policy).Statement) == 1 &&
      jsondecode(aws_iam_role.slack_webhook_reader[0].assume_role_policy).Statement[0].Effect == "Allow" &&
      jsondecode(aws_iam_role.slack_webhook_reader[0].assume_role_policy).Statement[0].Principal.AWS == var.slack_webhook_reader.principal_arn &&
      toset(flatten([
        jsondecode(aws_iam_role.slack_webhook_reader[0].assume_role_policy).Statement[0].Action
      ])) == toset(["sts:AssumeRole"])
    )

    error_message = "The role must trust only the configured bootstrap principal."
  }

  assert {
    condition = (
      length(jsondecode(aws_iam_role_policy.slack_webhook_reader[0].policy).Statement) == 1 &&
      jsondecode(aws_iam_role_policy.slack_webhook_reader[0].policy).Statement[0].Effect == "Allow" &&
      toset(flatten([
        jsondecode(aws_iam_role_policy.slack_webhook_reader[0].policy).Statement[0].Action
      ])) == toset(["secretsmanager:GetSecretValue"]) &&
      toset(flatten([
        jsondecode(aws_iam_role_policy.slack_webhook_reader[0].policy).Statement[0].Resource
      ])) == toset([var.slack_webhook_reader.secret_arn])
    )

    error_message = "The reader must have read-only access to the exact Slack webhook secret."
  }

  assert {
    condition = alltrue([
      for key, value in merge(var.tags, {
        service = "slack-webhook-reader"
      }) :
      aws_iam_role.slack_webhook_reader[0].tags[key] == value
    ])

    error_message = "The reader role must have the expected mandatory tags."
  }

  assert {
    condition = (
      output.slack_webhook_reader_role_arn ==
      aws_iam_role.slack_webhook_reader[0].arn
    )

    error_message = "The reader output must return the role ARN."
  }
}

run "slack_webhook_reader_rejects_wildcard_secret" {
  command = plan

  variables {
    slack_webhook_reader = {
      secret_arn    = "arn:aws:secretsmanager:eu-west-2:111122223333:secret:*"
      principal_arn = "arn:aws:iam::111122223333:role/AccountFullAccessRole"
    }
  }

  expect_failures = [var.slack_webhook_reader]
}

run "slack_webhook_reader_rejects_wildcard_principal" {
  command = plan

  variables {
    slack_webhook_reader = {
      secret_arn    = "arn:aws:secretsmanager:eu-west-2:111122223333:secret:linkly/monitoring/slack-webhooks-AbCdEf"
      principal_arn = "*"
    }
  }

  expect_failures = [var.slack_webhook_reader]
}

run "service_boundary_secret_reads" {
  command = apply

  assert {
    condition = [
      for s in jsondecode(aws_iam_policy.service_boundary.policy).Statement :
      flatten([s.Resource])
      if try(s.Sid, "") == "ReadServiceSecrets" &&
      s.Effect == "Allow" &&
      toset(flatten([s.Action])) == toset([
        "secretsmanager:GetSecretValue",
        "secretsmanager:DescribeSecret"
      ])
      ] == [[
        "arn:aws:secretsmanager:eu-west-2:111122223333:secret:linkly/apps/$${aws:PrincipalTag/team}/$${aws:PrincipalTag/service}/$${aws:PrincipalTag/environment}/*"
    ]]

    error_message = "Secret access must be restricted to the service principal's team, service and environment."
  }

  assert {
    condition = alltrue(flatten([
      for s in jsondecode(aws_iam_policy.service_boundary.policy).Statement : [
        for action in flatten([s.Action]) :
        !startswith(action, "secretsmanager:") ||
        contains([
          "secretsmanager:GetSecretValue",
          "secretsmanager:DescribeSecret"
        ], action)
      ] if s.Effect == "Allow"
    ]))

    error_message = "The service boundary must not grant additional Secrets Manager actions."
  }
}

# Automatic SQS monitoring discovery (TEAMBRAVO-122).
run "sqs_monitoring_discovery_permissions" {
  command = apply

  assert {
    condition = toset(flatten([
      for s in jsondecode(data.aws_iam_policy_document.sqs_monitoring.json).Statement :
      flatten([s.Action])
      ])) == toset([
      "cloudwatch:GetMetricStatistics",
      "cloudwatch:GetMetricData",
      "cloudwatch:ListMetrics",
      "tag:GetResources"
    ])
    error_message = "SQS monitoring must have only the required discovery and metric-read permissions."
  }

  assert {
    condition = alltrue([
      for s in jsondecode(data.aws_iam_policy_document.sqs_monitoring.json).Statement :
      s.Effect == "Allow" &&
      toset(flatten([s.Condition.StringEquals["aws:RequestedRegion"]])) == toset([var.aws_region])
    ])
    error_message = "SQS monitoring permissions must remain restricted to the approved AWS region."
  }
}
