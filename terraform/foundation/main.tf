module "iam" {
  source = "../modules/iam"

  project_name       = "linkly"
  github_repository  = "golden-path-teambravo@363236741/golden-path@1477074510"
  aws_region         = "eu-west-2"
  state_bucket_name  = "linkly-tfstate-264724983119-eu-west-2"
  platform_state_key = "platform/terraform.tfstate"

  tags = {
    team        = "platform"
    service     = "iam"
    environment = "shared"
    cost-centre = "platform"
  }
}

# Service ECR repository configurations
locals {
  ecr_repositories = {
    test-service = {
      team         = "platform"
      cost_centre  = "platform"
      force_delete = true
    }
  }
}

# Create an individual ECR repository for each service.
module "ecr" {
  source   = "../modules/ecr"
  for_each = local.ecr_repositories

  name         = "linkly/${each.key}"
  force_delete = each.value.force_delete

  tags = {
    team        = each.value.team
    service     = each.key
    environment = "shared"
    cost-centre = each.value.cost_centre
  }
}
# Import existing ECR resources from the previous Platform deployment.
import {
  to = module.ecr["test-service"].aws_ecr_repository.this
  id = "linkly/test-service"
}

import {
  to = module.ecr["test-service"].aws_ecr_lifecycle_policy.this
  id = "linkly/test-service"
}