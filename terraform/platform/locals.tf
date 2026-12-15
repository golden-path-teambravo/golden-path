locals {
  project_name = "linkly"

  azs = [
    "eu-west-2a",
    "eu-west-2b",
    "eu-west-2c"
  ]

  common_tags = {
    team        = "platform"
    environment = "shared"
    cost-centre = "platform"
  }

  # Service ECR repository configurations
  ecr_repositories = {
    test-service = {
      team         = "platform"
      cost_centre  = "platform"
      force_delete = true
    }
  }
}