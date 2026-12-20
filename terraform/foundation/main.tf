locals {
  project_name = "linkly"

  # One reviewed manifest per service keeps concurrent requests independent.
  ecr_services = {
    for filename in fileset("${path.module}/ecr-services", "*.json") :
    trimsuffix(filename, ".json") => jsondecode(file("${path.module}/ecr-services/${filename}"))
  }

  ecr_repositories = {
    for service, request in local.ecr_services : service => {
      team         = request.team
      cost_centre  = request.cost_centre
      force_delete = request.force_delete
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

  # ExternalDNS role (TEAMBRAVO-85): only with the project zone. Gated on the
  # domain, which is known at plan time; the zone ARN is not until it exists.
  external_dns_zone = var.project_domain == null ? null : {
    arn    = module.dns_zone.zone_arn
    domain = var.project_domain
  }

  tags = {
    team        = "platform"
    service     = "iam"
    environment = "shared"
    cost-centre = "platform"
  }

  ecr_publishers = {
    for service, request in local.ecr_services : service => {
      team        = request.team
      cost_centre = request.cost_centre
      environment = "ecr-${service}"
      # The service's own repository; test-service has none and keeps the platform repository.
      github_repository = try(request.github_repository, null)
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
