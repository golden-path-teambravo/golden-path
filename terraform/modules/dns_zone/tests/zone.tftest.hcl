# Offline tests: the AWS provider is mocked, so nothing is created.
mock_provider "aws" {
  mock_resource "aws_route53_zone" {
    defaults = {
      zone_id      = "Z0123456789ABCDEFGHIJ"
      arn          = "arn:aws:route53:::hostedzone/Z0123456789ABCDEFGHIJ"
      name_servers = ["ns-1.awsdns-01.org", "ns-2.awsdns-02.co.uk", "ns-3.awsdns-03.com", "ns-4.awsdns-04.net"]
    }
  }
}

variables {
  tags = {
    team        = "platform"
    service     = "dns"
    environment = "shared"
    cost-centre = "platform"
  }
}

run "no_domain_creates_nothing" {
  command = plan

  assert {
    condition     = length(aws_route53_zone.this) == 0
    error_message = "No zone may be planned without a domain."
  }
  assert {
    condition     = output.zone_id == null && output.zone_arn == null && output.zone_name == null
    error_message = "Outputs must be null without a domain."
  }
  assert {
    condition     = output.name_servers == []
    error_message = "name_servers must be an empty list without a domain."
  }
}

run "domain_creates_one_public_zone" {
  command = apply

  variables {
    domain = "linkly-project.co.uk"
  }

  assert {
    condition     = length(aws_route53_zone.this) == 1 && aws_route53_zone.this[0].name == "linkly-project.co.uk"
    error_message = "Exactly one zone for the domain is expected."
  }
  assert {
    condition     = length(aws_route53_zone.this[0].vpc) == 0
    error_message = "The zone must be public (no VPC association)."
  }
  assert {
    condition     = aws_route53_zone.this[0].force_destroy == false
    error_message = "force_destroy must stay false so records are never deleted with the zone."
  }
  assert {
    condition     = aws_route53_zone.this[0].tags["service"] == "dns" && length(aws_route53_zone.this[0].tags) == 4
    error_message = "The zone must carry the four mandatory tags."
  }
  assert {
    condition     = output.zone_id == "Z0123456789ABCDEFGHIJ" && output.zone_arn == "arn:aws:route53:::hostedzone/Z0123456789ABCDEFGHIJ"
    error_message = "Zone ID and ARN outputs are wrong."
  }
  assert {
    condition     = length(output.name_servers) == 4
    error_message = "Name server output is wrong."
  }
}

run "rejects_reserved_domain" {
  command = plan
  variables {
    domain = "linkly.test"
  }
  expect_failures = [var.domain]
}

run "rejects_example_domain" {
  command = plan
  variables {
    domain = "example.com"
  }
  expect_failures = [var.domain]
}

run "rejects_trailing_dot_and_uppercase" {
  command = plan
  variables {
    domain = "Linkly.co.uk."
  }
  expect_failures = [var.domain]
}

run "rejects_missing_tags" {
  command = plan
  variables {
    domain = "linkly-project.co.uk"
    tags   = { team = "platform" }
  }
  expect_failures = [var.tags]
}
