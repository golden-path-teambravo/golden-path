locals {
  project_name = "linkly"
}

data "aws_iam_role" "bootstrap_admin" {
  name = "AccountFullAccessRole"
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

  slack_webhook_reader = {
    secret_arn    = aws_secretsmanager_secret.slack_webhooks.arn
    principal_arn = data.aws_iam_role.bootstrap_admin.arn
  }

  tags = {
    team        = "platform"
    service     = "iam"
    environment = "shared"
    cost-centre = "platform"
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
