variable "project_domain" {
  description = "Registered project domain for the public Route 53 zone (TEAMBRAVO-84). Changed only through a reviewed PR; see docs/architecture/dns.md. Null creates no zone, but once the zone exists prevent_destroy blocks any plan that sets it back to null."
  type        = string
  default     = "project-hub.click"
}
