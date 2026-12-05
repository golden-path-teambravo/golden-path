variable "name" {
  description = "Name for all resources in this module"
  type        = string
}

variable "vpc_cidr" {
  description = "CIDR block for the VPC"
  type        = string
}

variable "tags" {
  description = "Tags applied to every resource in this module"
  type        = map(string)
  default     = {}
}

variable "azs" {
  description = "Availability zones to spread subnets across"
  type        = list(string)
}