terraform {
  backend "s3" {
    bucket              = "linkly-tfstate-264724983119-eu-west-2"
    key                 = "foundation/terraform.tfstate"
    region              = "eu-west-2"
    encrypt             = true
    use_lockfile        = true
    allowed_account_ids = ["264724983119"]
  }
}