variable "project_name" {
  description = "Name of the platform project"
  type        = string
}

variable "tags" {
  description = "Mandatory resource tags"
  type        = map(string)
}