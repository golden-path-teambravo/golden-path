variable "project_name" {
  description = "Project prefix used in the role name"
  type        = string
}

variable "service" {
  description = "Service name, used in the role name linkly-svc-<service>-<environment>"
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9]+(-[a-z0-9]+)*$", var.service)) && length(var.service) <= 40
    error_message = "service must be lowercase kebab-case and at most 40 characters."
  }
}

variable "environment" {
  description = "Environment this role serves; dev and prod always get separate roles"
  type        = string

  validation {
    condition     = contains(["dev", "prod"], var.environment)
    error_message = "environment must be dev or prod."
  }
}

variable "namespace" {
  description = "Kubernetes namespace of the service"
  type        = string
}

variable "service_account" {
  description = "Kubernetes service account used by the service"
  type        = string
}

variable "cluster_name" {
  description = "Name of the EKS cluster"
  type        = string
}

variable "boundary_arn" {
  description = "ARN of the permissions boundary every service role must carry"
  type        = string

  validation {
    condition     = can(regex("^arn:aws:iam::[0-9]{12}:policy/.+$", var.boundary_arn))
    error_message = "boundary_arn must be an IAM policy ARN."
  }
}

variable "queue_arns" {
  description = "ARNs of this service's own queues for this environment"
  type        = list(string)
  default     = []
}

variable "bucket_arns" {
  description = "ARNs of this service's own buckets for this environment"
  type        = list(string)
  default     = []

  validation {
    condition = (
      length(var.queue_arns) +
      length(var.bucket_arns) +
      length(var.secret_arns)
    ) > 0

    error_message = "Give at least one queue, bucket or secret ARN."
  }
}

variable "tags" {
  description = "Mandatory tags applied to every resource in this module"
  type        = map(string)

  validation {
    condition = alltrue([
      for key in ["team", "service", "environment", "cost-centre"] :
      try(length(trimspace(var.tags[key])) > 0, false)
    ])
    error_message = "All four mandatory tags must be present and non-empty."
  }

  validation {
    condition = try(alltrue([
      for key in ["team", "service", "environment", "cost-centre"] :
      can(regex("^[a-z0-9]+(-[a-z0-9]+)*$", var.tags[key]))
    ]), false)
    error_message = "Mandatory tag values must use lowercase kebab-case."
  }

  validation {
    condition     = contains(["dev", "staging", "prod", "shared"], try(var.tags["environment"], ""))
    error_message = "Environment must be dev, staging, prod or shared."
  }
}

variable "secret_arns" {
  description = "Full ARNs of this service's own Secrets Manager secrets"
  type        = list(string)
  default     = []

  validation {
    condition = alltrue([
      for arn in var.secret_arns :
      can(regex(
        "^arn:aws:secretsmanager:[a-z0-9-]+:[0-9]{12}:secret:[a-z0-9/-]+-[A-Za-z0-9]{6}$",
        arn
      ))
    ])
    error_message = "Secret ARNs must be complete Secrets Manager ARNs without wildcards."
  }

  validation {
    condition = alltrue([
      for arn in var.secret_arns :
      try(
        split(":", arn)[4] == split(":", var.boundary_arn)[4] &&
        startswith(
          split(":", arn)[6],
          "${var.project_name}/apps/${var.tags.team}/${var.service}/${var.environment}/"
        ),
        false
      )
    ])
    error_message = "Secret ARNs must belong to this service, environment and AWS account."
  }
}
