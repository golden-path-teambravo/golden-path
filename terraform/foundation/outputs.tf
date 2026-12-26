output "eks_cluster_role_arn" {
  description = "ARN of the EKS cluster role"
  value       = module.iam.eks_cluster_role_arn
}

output "eks_node_role_arn" {
  description = "ARN of the EKS worker node role"
  value       = module.iam.eks_node_role_arn
}

output "vpc_cni_role_arn" {
  description = "ARN of the VPC CNI role"
  value       = module.iam.vpc_cni_role_arn
}

output "github_oidc_provider_arn" {
  description = "ARN of the GitHub OIDC provider"
  value       = module.iam.github_oidc_provider_arn
}

output "terraform_plan_role_arn" {
  description = "ARN used by the CI/CD plan workflow"
  value       = module.iam.terraform_plan_role_arn
}

output "terraform_apply_role_arn" {
  description = "ARN used by the CI/CD apply workflow"
  value       = module.iam.terraform_apply_role_arn
}

output "foundation_boundary_arn" {
  description = "ARN of the foundation permissions boundary"
  value       = module.iam.foundation_boundary_arn
}

output "plan_boundary_arn" {
  description = "ARN of the Terraform plan permissions boundary"
  value       = module.iam.plan_boundary_arn
}

output "worker_role_arn" {
  description = "ARN of the hello-worker Pod Identity IAM role"
  value       = module.iam.worker_role_arn
}

output "load_balancer_controller_role_arn" {
  description = "ARN of the AWS Load Balancer Controller Pod Identity IAM role"
  value       = module.iam.load_balancer_controller_role_arn
}

output "resources_plan_role_arn" {
  description = "ARN of the resource request plan role"
  value       = module.iam.resources_plan_role_arn
}

output "resources_apply_role_arn" {
  description = "ARN of the resource request apply role"
  value       = module.iam.resources_apply_role_arn
}

output "resources_boundary_arn" {
  description = "ARN of the resource request permissions boundary"
  value       = module.iam.resources_boundary_arn
}

output "service_boundary_arn" {
  description = "ARN of the permissions boundary required on service roles"
  value       = module.iam.service_boundary_arn
}

output "project_zone_id" {
  description = "Route 53 hosted zone ID for the project domain, or null when no domain is set"
  value       = module.dns_zone.zone_id
}

output "project_zone_arn" {
  description = "Route 53 hosted zone ARN for the project domain, or null when no domain is set"
  value       = module.dns_zone.zone_arn
}

output "project_zone_name" {
  description = "Project domain of the hosted zone, or null when no domain is set"
  value       = module.dns_zone.zone_name
}

output "project_zone_name_servers" {
  description = "Name servers to set at the domain registrar, or an empty list when no domain is set"
  value       = module.dns_zone.name_servers
}

output "external_dns_role_arn" {
  description = "ARN of the ExternalDNS Pod Identity role, or null until the project zone exists"
  value       = module.iam.external_dns_role_arn
}

output "slack_webhook_reader_role_arn" {
  description = "ARN of the Slack webhook reader IAM role"
  value       = module.iam.slack_webhook_reader_role_arn
}
