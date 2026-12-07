variable "project_name" {
  description = "Name of the platform project"
  type        = string
}

variable "eks_cluster_role_arn" {
  description = "ARN of the EKS cluster IAM role"
  type        = string
}

variable "kubernetes_version" {
  description = "Kubernetes version for the EKS cluster"
  type        = string
}

variable "private_subnet_ids" {
  description = "IDs of the private subnets"
  type        = list(string)
}

variable "public_access_cidrs" {
  description = "CIDR blocks permitted to access the public EKS API endpoint"
  type        = list(string)
}

variable "tags" {
  description = "Mandatory resource tags applied by the module"
  type        = map(string)
  nullable    = false

  validation {
    condition = alltrue([
      for key in [
        "team",
        "service",
        "environment",
        "cost-centre"
      ] : try(length(trimspace(var.tags[key])) > 0, false)
    ])

    error_message = "All four mandatory tags must be present and non-empty."
  }

  validation {
    condition = try(
      alltrue([
        for key in [
          "team",
          "service",
          "environment",
          "cost-centre"
          ] : can(regex(
            "^[a-z0-9]+(-[a-z0-9]+)*$",
            var.tags[key]
        ))
      ]),
      false
    )

    error_message = "Mandatory tag values must use lowercase kebab-case."
  }

  validation {
    condition = contains(
      ["dev", "staging", "prod", "shared"],
      try(var.tags["environment"], "")
    )

    error_message = "Environment must be dev, staging, prod or shared."
  }
}
