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
  description = "Approved public IPv4 CIDRs permitted to access the EKS API endpoint"
  type        = list(string)
  nullable    = false

  validation {
    condition = (
      length(var.public_access_cidrs) > 0 &&
      alltrue([
        for cidr in var.public_access_cidrs :
        try(can(cidrnetmask(cidr)) && endswith(cidr, "/32"), false)
      ])
    )

    error_message = "Provide at least one valid IPv4 /32 CIDR."
  }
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

variable "eks_node_role_arn" {
  description = "ARN of the EKS worker node IAM role"
  type        = string
}

variable "instance_types" {
  description = "EC2 instance types for the managed node group"
  type        = list(string)
}

variable "capacity_type" {
  description = "EC2 capacity type for the managed node group"
  type        = string

  validation {
    condition     = contains(["ON_DEMAND", "SPOT"], var.capacity_type)
    error_message = "Capacity type must be ON_DEMAND or SPOT."
  }
}

variable "desired_size" {
  description = "Desired number of worker nodes"
  type        = number

  validation {
    condition = (
      var.desired_size == floor(var.desired_size) &&
      var.desired_size >= 0
    )

    error_message = "Desired size must be a non-negative whole number."
  }
}

variable "min_size" {
  description = "Minimum number of worker nodes"
  type        = number

  validation {
    condition = (
      var.min_size == floor(var.min_size) &&
      var.min_size >= 0
    )

    error_message = "Minimum size must be a non-negative whole number."
  }
}

variable "max_size" {
  description = "Maximum number of worker nodes"
  type        = number

  validation {
    condition = (
      var.max_size == floor(var.max_size) &&
      var.max_size >= 1
    )

    error_message = "Maximum size must be a positive whole number."
  }
}

variable "disk_size" {
  description = "Root EBS volume size in GiB for each worker node"
  type        = number

  validation {
    condition     = var.disk_size >= 20
    error_message = "Worker node root volumes must be at least 20 GiB."
  }
}

variable "vpc_cni_role_arn" {
  description = "ARN of the VPC CNI Pod Identity IAM role"
  type        = string
}

variable "admin_principal_arns" {
  description = "IAM principal ARNs granted EKS cluster administrator access"
  type        = set(string)
  nullable    = false

  validation {
    condition = length(var.admin_principal_arns) > 0

    error_message = "At least one cluster administrator must be configured."
  }

  validation {
    condition = alltrue([
      for arn in var.admin_principal_arns :
      can(regex("^arn:aws:iam::[0-9]{12}:(role|user)/.+$", arn))
    ])

    error_message = "Administrator principals must be valid IAM role or user ARNs."
  }
}

variable "squad_principal_arns" {
  description = "Map of squad name to IAM principal ARN; each gets the Kubernetes group <squad>-developers"
  type        = map(string)
  default     = {}
}
