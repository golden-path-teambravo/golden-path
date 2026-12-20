variable "domain" {
  description = "Project domain for the public hosted zone, e.g. example.com. Null creates nothing."
  type        = string
  default     = null

  validation {
    condition = var.domain == null ? true : (
      length(var.domain) <= 253 &&
      can(regex("^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?$", var.domain))
    )
    error_message = "domain must be a lowercase DNS name without a trailing dot, e.g. example.com."
  }

  # Reserved names (RFC 2606, RFC 6761) never resolve publicly, so a zone for
  # them could not be delegated.
  validation {
    condition = var.domain == null ? true : !can(regex(
      "(^|\\.)(test|example|invalid|localhost|local|internal)$|(^|\\.)example\\.(com|net|org)$", var.domain
    ))
    error_message = "domain must be a real, registered public domain, not a reserved test name."
  }
}

variable "tags" {
  description = "Mandatory resource tags applied to the hosted zone"
  type        = map(string)
  nullable    = false

  validation {
    condition = alltrue([
      for key in ["team", "service", "environment", "cost-centre"] :
      try(length(trimspace(var.tags[key])) > 0, false)
    ])
    error_message = "All four mandatory tags must be present and non-empty."
  }
}
