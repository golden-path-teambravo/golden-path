# EKS cluster output
output "eks_cluster_role_arn" {
  description = "ARN of the EKS cluster IAM role"
  value       = aws_iam_role.eks_cluster.arn

  depends_on = [
    aws_iam_role_policy_attachment.eks_cluster
  ]
}

# EC2 worker output
output "eks_node_role_arn" {
  description = "ARN of the EKS worker node IAM role"
  value       = aws_iam_role.eks_node.arn

  depends_on = [
    aws_iam_role_policy_attachment.eks_worker_node,
    aws_iam_role_policy_attachment.eks_node_ecr
  ]
}

# VPC CNI output
output "vpc_cni_role_arn" {
  description = "ARN of the VPC CNI IAM role"
  value       = aws_iam_role.vpc_cni.arn

  depends_on = [
    aws_iam_role_policy_attachment.vpc_cni
  ]
}

# GitHub OIDC output
output "github_oidc_provider_arn" {
  description = "ARN of the GitHub Actions OIDC provider"
  value       = aws_iam_openid_connect_provider.github.arn
}

# Terraform plan role output
output "terraform_plan_role_arn" {
  description = "ARN of the Terraform plan IAM role"
  value       = aws_iam_role.terraform_plan.arn

  depends_on = [
    aws_iam_role_policy.terraform_plan
  ]
}

# Terraform apply role output
output "terraform_apply_role_arn" {
  description = "ARN of the Terraform apply IAM role"
  value       = aws_iam_role.terraform_apply.arn

  depends_on = [
    aws_iam_role_policy.terraform_apply
  ]
}

# Foundation permissions boundary output
output "foundation_boundary_arn" {
  description = "ARN of the foundation permissions boundary"
  value       = aws_iam_policy.foundation_boundary.arn
}

# Plan permissions boundary output
output "plan_boundary_arn" {
  description = "ARN of the Terraform plan permissions boundary"
  value       = aws_iam_policy.plan_boundary.arn
}

# Worker Pod Identity role ARN
output "worker_role_arn" {
  description = "ARN of the hello-worker Pod Identity IAM role"
  value       = aws_iam_role.worker.arn

  depends_on = [
    aws_iam_role_policy.worker_queue
  ]
}

# AWS Load Balancer Controller Pod Identity role ARN
output "load_balancer_controller_role_arn" {
  description = "ARN of the AWS Load Balancer Controller Pod Identity IAM role"
  value       = aws_iam_role.load_balancer_controller.arn

  depends_on = [
    aws_iam_role_policy.load_balancer_controller
  ]
}

# Resource request pipeline role and boundary ARNs
output "resources_plan_role_arn" {
  description = "ARN of the resource request plan role"
  value       = aws_iam_role.resources_plan.arn
}

output "resources_apply_role_arn" {
  description = "ARN of the resource request apply role"
  value       = aws_iam_role.resources_apply.arn
}

output "resources_boundary_arn" {
  description = "ARN of the resource request permissions boundary"
  value       = aws_iam_policy.resources_boundary.arn
}

# Service role permissions boundary, attached to every linkly-svc-* role
output "service_boundary_arn" {
  description = "ARN of the permissions boundary required on service roles"
  value       = aws_iam_policy.service_boundary.arn
}
output "external_dns_role_arn" {
  description = "ARN of the ExternalDNS Pod Identity role, or null until the project zone exists"
  value       = one(aws_iam_role.external_dns[*].arn)

  depends_on = [
    aws_iam_role_policy.external_dns
  ]
}

output "slack_webhook_reader_role_arn" {
  description = "ARN of the Slack webhook reader IAM role"
  value       = one(aws_iam_role.slack_webhook_reader[*].arn)

  depends_on = [
    aws_iam_role_policy.slack_webhook_reader
  ]
}
