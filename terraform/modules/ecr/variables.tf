variable "name" {
  description = "Name of the service ECR repository"
  type        = string
}

variable "tags" {
  description = "Resource ownership and cost allocation tags"
  type        = map(string)
}

variable "force_delete" {
  description = "Allow deletion of a repository containing images"
  type        = bool
  default     = false
}