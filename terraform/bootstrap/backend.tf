terraform {
  backend "s3" {
    bucket              = "linkly-tfstate-264724983119-eu-north-1"
    key                 = "bootstrap/terraform.tfstate"
    region              = "eu-north-1"
    encrypt             = true
    use_lockfile        = true
    allowed_account_ids = ["264724983119"]
  }
}