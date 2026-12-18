variable "project_name" {
  description = "Name of the platform project"
  type        = string
}

variable "tags" {
  description = "Mandatory resource tags"
  type        = map(string)
  nullable    = false

  validation {
    condition = alltrue([
      for key in ["team", "service", "environment", "cost-centre"] :
      try(trimspace(var.tags[key]) != "", false)
    ])

    error_message = "Tags must contain non-empty team, service, environment and cost-centre values."
  }
}

# GitHub Actions configuration
variable "github_repository" {
  description = "Immutable GitHub OIDC repository identifier in owner@owner_id/repository@repository_id format"
  type        = string
  nullable    = false

  validation {
    condition = can(regex(
      "^[A-Za-z0-9_.-]+@[0-9]+/[A-Za-z0-9_.-]+@[0-9]+$",
      var.github_repository
    ))

    error_message = "GitHub repository must use the immutable OIDC format: owner@owner_id/repository@repository_id."
  }
}

# Terraform remote state configuration
variable "state_bucket_name" {
  description = "S3 bucket storing Terraform remote state"
  type        = string
}

variable "platform_state_key" {
  description = "S3 object key for platform Terraform state"
  type        = string
}

variable "resources_state_key" {
  description = "S3 object key for service resource request Terraform state"
  type        = string
}

variable "aws_region" {
  description = "Approved AWS deployment region"
  type        = string
}
variable "ecr_publishers" {
  description = "Service-specific ECR publishing configurations"

  type = map(object({
    team        = string
    cost_centre = string
    environment = string
  }))

  default = {}
}