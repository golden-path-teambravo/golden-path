# Public hosted zone for the project domain (TEAMBRAVO-84). Nothing is created
# until a domain is set. The zone outlives platform teardown: it holds the
# delegation that the registrar points to, and recreating it would change the
# name servers.
resource "aws_route53_zone" "this" {
  count = var.domain == null ? 0 : 1

  name          = var.domain
  comment       = "Linkly public zone. Managed by terraform/foundation."
  force_destroy = false

  tags = var.tags

  lifecycle {
    prevent_destroy = true
  }
}
