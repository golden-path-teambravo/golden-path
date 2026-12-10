data "terraform_remote_state" "foundation" {
  backend = "s3"

  config = {
    bucket              = "linkly-tfstate-264724983119-eu-west-2"
    key                 = "foundation/terraform.tfstate"
    region              = "eu-west-2"
    encrypt             = true
    allowed_account_ids = ["264724983119"]
  }
}
