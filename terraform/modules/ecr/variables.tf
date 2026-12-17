variable "name" {
  description = "Name of the service ECR repository"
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

variable "force_delete" {
  description = "Allow deletion of a repository containing images"
  type        = bool
  default     = false
}