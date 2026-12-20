variable "kubernetes_version" {
  description = "Kubernetes version for the shared EKS cluster"
  type        = string
  default     = "1.36"
}

variable "instance_types" {
  description = "EC2 instance types for the managed node group"
  type        = list(string)
  default     = ["t3.medium"]
}

variable "desired_size" {
  description = "Desired number of EKS worker nodes"
  type        = number
  default     = 3
}

variable "min_size" {
  description = "Minimum number of EKS worker nodes"
  type        = number
  default     = 3
}

variable "max_size" {
  description = "Maximum number of EKS worker nodes"
  type        = number
  default     = 4
}

variable "disk_size" {
  description = "Root EBS volume size in GiB for each EKS worker"
  type        = number
  default     = 20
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

variable "admin_principal_arns" {
  description = "IAM principals granted EKS cluster administrator access"
  type        = set(string)
  nullable    = false

  default = [
    "arn:aws:iam::264724983119:role/managed/AccountFullAccessRole"
  ]
}

variable "squad_principal_arns" {
  description = "Map of squad name to IAM principal ARN; each gets the Kubernetes group <squad>-developers"
  type        = map(string)
  default     = {}
}
variable "enable_external_dns" {
  description = "Associate the ExternalDNS role with its service account (TEAMBRAVO-85). Keep false until the project zone exists and the Ingress hostname policy is enforced; see kubernetes/platform/README.md."
  type        = bool
  default     = false
}
