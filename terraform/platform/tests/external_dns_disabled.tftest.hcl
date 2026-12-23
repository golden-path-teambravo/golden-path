# Offline check that the platform neither looks up the ExternalDNS role nor
# associates it while enable_external_dns is false, the default (TEAMBRAVO-85).
# This is what lets Platform Plan pass before the role exists. Plan only, with
# fake credentials: only the roles that must already exist are overridden, so a
# lookup of the ExternalDNS role would fail. Run from terraform/platform:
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

# Required input with no default; a documentation address (RFC 5737).
variables {
  public_access_cidrs = ["198.51.100.10/32"]
}

override_data {
  target = data.aws_iam_role.eks_cluster
  values = { arn = "arn:aws:iam::111122223333:role/linkly-eks-cluster-role" }
}

override_data {
  target = data.aws_iam_role.eks_node
  values = { arn = "arn:aws:iam::111122223333:role/linkly-eks-node-role" }
}

override_data {
  target = data.aws_iam_role.vpc_cni
  values = { arn = "arn:aws:iam::111122223333:role/linkly-vpc-cni-role" }
}

override_data {
  target = data.aws_iam_role.worker
  values = { arn = "arn:aws:iam::111122223333:role/linkly-hello-worker-role" }
}

override_data {
  target = data.aws_iam_role.sqs_monitoring
  values = { arn = "arn:aws:iam::111122223333:role/linkly-sqs-monitoring-role" }
}

override_data {
  target = data.aws_iam_role.load_balancer_controller
  values = { arn = "arn:aws:iam::111122223333:role/linkly-aws-load-balancer-controller-role" }
}

# The S3 gateway endpoint service name is looked up from AWS (#77).
override_data {
  target = module.vpc.data.aws_vpc_endpoint_service.s3
  values = { service_name = "com.amazonaws.eu-west-2.s3" }
}

# EKS add-on versions are looked up from AWS; the version does not matter here.
override_data {
  target = module.eks.data.aws_eks_addon_version.this
  values = { version = "v0.0.0-eksbuild.1" }
}

run "external_dns_disabled_by_default" {
  command = plan

  assert {
    condition     = length(data.aws_iam_role.external_dns) == 0
    error_message = "The ExternalDNS role must not be looked up while enable_external_dns is false."
  }

  assert {
    condition     = length(aws_eks_pod_identity_association.external_dns) == 0
    error_message = "No ExternalDNS Pod Identity association while enable_external_dns is false."
  }

  assert {
    condition     = aws_eks_pod_identity_association.load_balancer_controller.service_account == "aws-load-balancer-controller"
    error_message = "The load balancer controller association is always created."
  }
}
