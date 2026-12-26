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

variable "external_dns_zone" {
  description = "Project hosted zone that ExternalDNS may change (TEAMBRAVO-85): its ARN and domain. Null creates no ExternalDNS role."
  type = object({
    arn    = string
    domain = string
  })
  default = null

  validation {
    condition     = var.external_dns_zone == null ? true : can(regex("^arn:aws:route53:::hostedzone/Z[A-Z0-9]+$", var.external_dns_zone.arn))
    error_message = "external_dns_zone.arn must be one exact hosted zone ARN (no wildcard)."
  }

  # The domain becomes the record-name condition "*.<domain>", which Route 53
  # compares in lowercase without a trailing dot.
  validation {
    condition     = var.external_dns_zone == null ? true : can(regex("^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?$", var.external_dns_zone.domain))
    error_message = "external_dns_zone.domain must be a lowercase domain name without wildcards or a trailing dot."
  }
}

variable "slack_webhook_reader" {
  description = "Slack webhook secret and trusted bootstrap IAM principal"

  type = object({
    secret_arn    = string
    principal_arn = string
  })

  default = null

  validation {
    condition = var.slack_webhook_reader == null ? true : can(regex(
      "^arn:aws:secretsmanager:[a-z0-9-]+:[0-9]{12}:secret:[a-zA-Z0-9/_+=.@-]+-[a-zA-Z0-9]{6}$",
      var.slack_webhook_reader.secret_arn
    ))

    error_message = "The secret ARN must identify one exact Secrets Manager secret."
  }

  validation {
    condition = var.slack_webhook_reader == null ? true : can(regex(
      "^arn:aws:iam::[0-9]{12}:role/[a-zA-Z0-9/_+=,.@-]+$",
      var.slack_webhook_reader.principal_arn
    ))

    error_message = "The trusted principal must be one exact IAM role ARN."
  }
}
