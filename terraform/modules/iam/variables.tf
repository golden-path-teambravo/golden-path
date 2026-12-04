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
  description = "GitHub repository authorised to access AWS"
  type        = string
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

variable "aws_region" {
  description = "Approved AWS deployment region"
  type        = string
}
