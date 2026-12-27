# Offline checks of the project domain in foundation (TEAMBRAVO-84,
# TEAMBRAVO-85). Plan only, with fake credentials: the account lookup is
# overridden, so a plan that read any other AWS resource would fail. Run from
# terraform/foundation:
#   terraform init -backend=false && terraform test

provider "aws" {
  region                      = "eu-west-2"
  access_key                  = "offline-test"
  secret_key                  = "offline-test"
  skip_credentials_validation = true
  skip_requesting_account_id  = true
  skip_metadata_api_check     = true
  skip_region_validation      = true
}

override_data {
  target = module.iam.data.aws_caller_identity.current
  values = { account_id = "111122223333" }
}

override_data {
  target = data.aws_iam_role.bootstrap_admin

  values = {
    arn = "arn:aws:iam::111122223333:role/AccountFullAccessRole"
  }
}

run "agreed_domain_plans_its_zone" {
  command = plan

  assert {
    condition     = var.project_domain == "project-hub.click"
    error_message = "project_domain must stay the agreed domain, project-hub.click, unless changed through a reviewed PR."
  }
  assert {
    condition     = output.project_zone_name == "project-hub.click"
    error_message = "Foundation must plan the hosted zone for the agreed domain."
  }
}

run "no_domain_creates_no_zone_or_external_dns_role" {
  command = plan

  variables {
    project_domain = null
  }

  assert {
    condition = (
      output.project_zone_id == null && output.project_zone_arn == null &&
      output.project_zone_name == null && length(output.project_zone_name_servers) == 0
    )
    error_message = "Without project_domain, foundation must not create a hosted zone."
  }

  assert {
    condition     = output.external_dns_role_arn == null
    error_message = "Without project_domain, foundation must not create the ExternalDNS role."
  }
}
