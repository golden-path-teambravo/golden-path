module "vpc" {
  source = "../modules/vpc"

  name     = local.project_name
  vpc_cidr = "10.0.0.0/16"
  azs      = local.azs

  tags = merge(local.common_tags, {
    service = "networking"
  })
}
