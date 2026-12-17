variable "name" {
  description = "Name for the worker queue"
  type        = string
}

variable "cluster_name" {
  description = "Name of the EKS cluster the worker runs in"
  type        = string
}

variable "namespace" {
  description = "Kubernetes namespace of the worker"
  type        = string
}

variable "service_account" {
  description = "Kubernetes service account used by the worker"
  type        = string
}

variable "role_arn" {
  description = "ARN of the IAM role the worker uses to read the queue"
  type        = string
}

variable "tags" {
  description = "Mandatory tags applied to every resource in this module"
  type        = map(string)

  validation {
    condition = alltrue([
      for key in ["team", "service", "environment", "cost-centre"] :
      trimspace(lookup(var.tags, key, "")) != ""
    ])
    error_message = "tags must include non-empty values team, service, environment and cost-centre."
  }
}