# AWS creates this route table with the regional NAT gateway. Manage only its
# tags here; AWS continues to own the route table, routes and association.
resource "aws_ec2_tag" "regional_nat_route_table" {
  for_each = merge(var.tags, {
    Name = "${var.name}-nat-rt"
  })

  resource_id = aws_nat_gateway.this.route_table_id
  key         = each.key
  value       = each.value
}
