variable "name" {
  description = "Name for all resources in this module"
  type        = string
}

variable "vpc_cidr" {
  description = "CIDR block for the VPC"
  type        = string
}


variable "azs" {
  description = "Availability zones to spread subnets across"
  type        = list(string)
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