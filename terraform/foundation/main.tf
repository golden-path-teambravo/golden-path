locals {
  project_name = "linkly"

  ecr_repositories = {
    test-service = {
      team         = "platform"
      cost_centre  = "platform"
      force_delete = true
    }
  }
}

module "iam" {
  source = "../modules/iam"

  project_name        = local.project_name
  github_repository   = "golden-path-teambravo@363236741/golden-path@1477074510"
  aws_region          = "eu-west-2"
  state_bucket_name   = "linkly-tfstate-264724983119-eu-west-2"
  platform_state_key  = "platform/terraform.tfstate"
  resources_state_key = "resources/terraform.tfstate"

  tags = {
    team        = "platform"
    service     = "iam"
    environment = "shared"
    cost-centre = "platform"
  }

  ecr_publishers = {
    test-service = {
      team        = "platform"
      cost_centre = "platform"
      environment = "ecr-test-service"
    }
  }
}

# Create an individual ECR repository for each service.
module "ecr" {
  source   = "../modules/ecr"
  for_each = local.ecr_repositories

  name         = "${local.project_name}/${each.key}"
  force_delete = each.value.force_delete

  tags = {
    team        = each.value.team
    service     = each.key
    environment = "shared"
    cost-centre = each.value.cost_centre
  }
}

# Public hosted zone for the project domain. Created only once project_domain
# is set; kept through platform teardown.
module "dns_zone" {
  source = "../modules/dns_zone"

  domain = var.project_domain

  tags = {
    team        = "platform"
    service     = "dns"
    environment = "shared"
    cost-centre = "platform"
  }
}
