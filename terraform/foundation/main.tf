module "iam" {
  source = "../modules/iam"

  project_name        = "linkly"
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
}