variable "service_manifest_dir" {
  description = "Directory, relative to this module, holding one <service>.json resource manifest per service"
  type        = string
  default     = "services"

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9/_-]*$", var.service_manifest_dir)) && !strcontains(var.service_manifest_dir, "..")
    error_message = "service_manifest_dir must be a relative path inside this module."
  }
}

variable "enable_access_test_resources" {
  description = "Create the temporary access-test queues, bucket and Pod Identity roles for live acceptance testing"
  type        = bool
  default     = false
}
