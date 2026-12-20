output "zone_id" {
  description = "Hosted zone ID, or null when no domain is set"
  value       = one(aws_route53_zone.this[*].zone_id)
}

output "zone_arn" {
  description = "Hosted zone ARN, or null when no domain is set"
  value       = one(aws_route53_zone.this[*].arn)
}

output "zone_name" {
  description = "Hosted zone name, or null when no domain is set"
  value       = one(aws_route53_zone.this[*].name)
}

output "name_servers" {
  description = "Name servers to set at the registrar, or an empty list when no domain is set"
  value       = try(aws_route53_zone.this[0].name_servers, [])
}
