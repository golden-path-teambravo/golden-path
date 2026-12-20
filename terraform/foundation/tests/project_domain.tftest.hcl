# Offline check that foundation creates nothing for DNS while project_domain is
# unset (TEAMBRAVO-84). Plan only, with fake credentials: the account lookup is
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

run "no_domain_creates_no_zone" {
  command = plan

  assert {
    condition = (
      output.project_zone_id == null && output.project_zone_arn == null &&
      output.project_zone_name == null && length(output.project_zone_name_servers) == 0
    )
    error_message = "Without project_domain, foundation must not create a hosted zone."
  }
}
