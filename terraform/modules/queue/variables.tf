variable "name" {
  description = "Queue name; the dead-letter queue is named <name>-dlq"
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9-]{1,76}$", var.name))
    error_message = "name must be 1-76 lowercase letters, numbers or hyphens."
  }
}

variable "message_retention_seconds" {
  description = "How long the main queue keeps a message (default 4 days)"
  type        = number
  default     = 345600

  validation {
    condition     = var.message_retention_seconds >= 60 && var.message_retention_seconds <= 1209600
    error_message = "message_retention_seconds must be between 60 (1 minute) and 1209600 (14 days)."
  }
}

variable "dlq_message_retention_seconds" {
  description = "How long the dead-letter queue keeps a failed message (default 14 days)"
  type        = number
  default     = 1209600

  validation {
    condition     = var.dlq_message_retention_seconds >= 60 && var.dlq_message_retention_seconds <= 1209600
    error_message = "dlq_message_retention_seconds must be between 60 (1 minute) and 1209600 (14 days)."
  }
}

variable "max_receive_count" {
  description = "How many times a message is tried before it moves to the dead-letter queue"
  type        = number
  default     = 3

  validation {
    condition     = var.max_receive_count >= 1 && var.max_receive_count <= 10
    error_message = "max_receive_count must be between 1 and 10."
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