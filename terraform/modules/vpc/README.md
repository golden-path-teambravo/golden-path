# Regional NAT route table tags

AWS automatically creates a route table for the regional NAT gateway. Tags on
the NAT gateway do not automatically reach this route table.

`tags.tf` adds the module's tags and a `Name` tag using the route table ID
exported by the NAT gateway. Terraform manages only those individual tags.
AWS continues to manage the table, its routes and its NAT association. Do not
import this table as an `aws_route_table` resource or hard-code its ID.

## Check after deployment

1. Review the platform plan. This change should add individual tag resources
   without replacing the NAT gateway or changing routes.
2. Apply the approved plan through the platform pipeline.
3. Open the regional NAT gateway's associated route table and confirm `team`,
   `service`, `environment`, `cost-centre` and `Name` are present. Check that the
   existing internet gateway route and NAT association are unchanged.
4. Confirm a test workload still has outbound access, then run another platform
   plan and confirm there are no changes.

During the normal platform teardown, Terraform removes these tags before the
NAT gateway is deleted. AWS handles deletion of its automatically created table.

References:
- [Regional NAT gateways](https://docs.aws.amazon.com/vpc/latest/userguide/nat-gateways-regional.html)
- [NAT gateway route table ID](https://registry.terraform.io/providers/hashicorp/aws/6.74.0/docs/resources/nat_gateway#route_table_id)
- [Individual EC2 tags](https://registry.terraform.io/providers/hashicorp/aws/6.74.0/docs/resources/ec2_tag)
