variable "name" {
  description = "Bucket name; must be unique across all of AWS"
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$", var.name))
    error_message = "name must be 3-63 lowercase letters, numbers or hyphens, starting and ending with a letter or number."
  }
}

variable "noncurrent_version_retention_days" {
  description = "How long old versions of overwritten or deleted files are kept (default 30 days)"
  type        = number
  default     = 30

  validation {
    condition     = var.noncurrent_version_retention_days >= 1 && var.noncurrent_version_retention_days <= 365
    error_message = "noncurrent_version_retention_days must be between 1 and 365."
  }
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