# Explicitly approved application secret grants.
# Secret contents are managed outside Terraform.
#
# TEAMBRAVO-91: temporary dev-only application secret validation.

locals {
  service_secret_arns = {
    "eid-e2e-web/dev" = [
      "arn:aws:secretsmanager:eu-west-2:264724983119:secret:linkly/apps/growth/eid-e2e-web/dev/teambravo-91-test-d7M245"
    ]
  }
}
