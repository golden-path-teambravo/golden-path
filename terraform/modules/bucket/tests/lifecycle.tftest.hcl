# Offline checks for the bucket lifecycle rules (TEAMBRAVO-117 backstop).
# No AWS API is called: credentials are fake and plan only evaluates the
# configuration. Run from terraform/modules/bucket:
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

variables {
  name = "linkly-orders-api-dev-111122223333"

  tags = {
    team        = "growth"
    service     = "orders-api"
    environment = "dev"
    cost-centre = "growth"
  }
}

run "lifecycle_rules" {
  command = plan

  assert {
    condition     = jsonencode(sort([for r in aws_s3_bucket_lifecycle_configuration.this.rule : r.id])) == jsonencode(["access-test-current", "access-test-versions", "expire-old-versions"])
    error_message = "Expected exactly the expire-old-versions rule and the two access-test rules."
  }

  # The existing whole-bucket rule is unchanged: no expiry of current objects
  assert {
    condition = jsonencode([
      for r in aws_s3_bucket_lifecycle_configuration.this.rule : {
        prefix     = r.filter[0].prefix
        expiration = length(r.expiration)
        noncurrent = r.noncurrent_version_expiration[0].noncurrent_days
        multipart  = r.abort_incomplete_multipart_upload[0].days_after_initiation
      } if r.id == "expire-old-versions"
    ]) == jsonencode([{ prefix = "", expiration = 0, noncurrent = 30, multipart = 7 }])
    error_message = "expire-old-versions must stay a whole-bucket rule that keeps current objects and keeps old versions for 30 days."
  }

  # Every other rule, the only ones that expire current objects or delete
  # markers, is limited to the test prefix
  assert {
    condition = alltrue([
      for r in aws_s3_bucket_lifecycle_configuration.this.rule :
      r.filter[0].prefix == "_linkly-access-test/" && r.status == "Enabled"
      if r.id != "expire-old-versions"
    ])
    error_message = "The access-test rules must be enabled and limited to the _linkly-access-test/ prefix."
  }

  assert {
    condition = jsonencode([
      for r in aws_s3_bucket_lifecycle_configuration.this.rule : {
        days       = r.expiration[0].days
        noncurrent = length(r.noncurrent_version_expiration)
      } if r.id == "access-test-current"
    ]) == jsonencode([{ days = 1, noncurrent = 0 }])
    error_message = "access-test-current must expire current test objects after 1 day."
  }

  assert {
    condition = jsonencode([
      for r in aws_s3_bucket_lifecycle_configuration.this.rule : {
        noncurrent    = r.noncurrent_version_expiration[0].noncurrent_days
        delete_marker = r.expiration[0].expired_object_delete_marker
      } if r.id == "access-test-versions"
    ]) == jsonencode([{ noncurrent = 1, delete_marker = true }])
    error_message = "access-test-versions must remove noncurrent test versions after 1 day and expired delete markers."
  }
}
