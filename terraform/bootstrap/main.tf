provider "aws" {
  region              = "eu-west-2"
  allowed_account_ids = ["264724983119"]

  default_tags {
    tags = {
      team        = "platform"
      service     = "terraform-state"
      environment = "shared"
      cost-centre = "platform"
    }
  }
}

data "aws_caller_identity" "current" {}

# Create the shared Terraform state bucket
resource "aws_s3_bucket" "terraform_state" {
  bucket = "linkly-tfstate-${data.aws_caller_identity.current.account_id}-eu-west-2"

  force_destroy = false

  lifecycle {
    prevent_destroy = true
  }
}

# Enable state version history
resource "aws_s3_bucket_versioning" "state" {
  bucket = aws_s3_bucket.terraform_state.id

  versioning_configuration {
    status = "Enabled"
  }
}

# Enable encryption at rest
resource "aws_s3_bucket_server_side_encryption_configuration" "state" {
  bucket = aws_s3_bucket.terraform_state.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

# Block all public access
resource "aws_s3_bucket_public_access_block" "state" {
  bucket = aws_s3_bucket.terraform_state.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# Block public access for every bucket in the account, whatever each bucket's own settings
resource "aws_s3_account_public_access_block" "this" {
  block_public_acls       = true
  ignore_public_acls      = true
  block_public_policy     = true
  restrict_public_buckets = true
}

# Return the bucket name for backend configuration
output "state_bucket_name" {
  value = aws_s3_bucket.terraform_state.id
}