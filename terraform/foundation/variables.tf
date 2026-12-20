variable "project_domain" {
  description = "Registered project domain for the public Route 53 zone (TEAMBRAVO-84). Null, the default, creates nothing. Set it through a reviewed PR; see docs/architecture/dns.md."
  type        = string
  default     = null
}
