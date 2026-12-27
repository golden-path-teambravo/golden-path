# Service resource requests, planned on the PR and applied after approval by terraform-resources.yml.

data "aws_caller_identity" "current" {}

locals {
  project_name         = "linkly"
  cluster_name         = "linkly-eks"
  service_boundary_arn = "arn:aws:iam::${data.aws_caller_identity.current.account_id}:policy/linkly-svc-boundary"
}

# access-test service for the links squad, in dev and prod.
# Used to prove that each environment's role can only reach its own queue.
module "access_test_queue" {
  source   = "../modules/queue"
  for_each = var.enable_access_test_resources ? toset(["dev", "prod"]) : toset([])

  name = "${local.project_name}-access-test-${each.key}"

  tags = {
    team        = "links"
    service     = "access-test"
    environment = each.key
    cost-centre = "links"
  }
}

# S3 bucket for private endpoint access verification
module "access_test_bucket" {
  source = "../modules/bucket"
  count  = var.enable_access_test_resources ? 1 : 0

  name = "${local.project_name}-access-test-dev-${data.aws_caller_identity.current.account_id}"

  tags = {
    team        = "links"
    service     = "access-test"
    environment = "dev"
    cost-centre = "links"
  }
}

module "access_test_access" {
  source   = "../modules/service-access"
  for_each = var.enable_access_test_resources ? toset(["dev", "prod"]) : toset([])

  project_name    = local.project_name
  service         = "access-test"
  environment     = each.key
  namespace       = "links-${each.key}"
  service_account = "access-test-service"
  cluster_name    = local.cluster_name
  boundary_arn    = local.service_boundary_arn
  queue_arns      = [module.access_test_queue[each.key].queue_arn]

  bucket_arns = each.key == "dev" ? [module.access_test_bucket[0].bucket_arn] : []

  tags = {
    team        = "links"
    service     = "access-test"
    environment = each.key
    cost-centre = "links"
  }
}
