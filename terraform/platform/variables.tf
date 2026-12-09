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
  description = "CIDR blocks permitted to access the public EKS API endpoint"
  type        = list(string)
  nullable    = false
  default     = ["0.0.0.0/0"]
}

variable "admin_principal_arns" {
  description = "IAM principals granted EKS cluster administrator access"
  type        = set(string)
  nullable    = false

  default = [
    "arn:aws:iam::264724983119:role/managed/AccountFullAccessRole"
  ]
}
