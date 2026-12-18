variable "name" {
  description = "Name of the service ECR repository"
  type        = string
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
    condition = try(
      contains(
        ["dev", "staging", "prod", "shared"],
        var.tags["environment"]
      ),
      false
    )

    error_message = "Environment must be dev, staging, prod or shared."
  }
}

variable "force_delete" {
  description = "Allow deletion of a repository containing images"
  type        = bool
  default     = false
}
