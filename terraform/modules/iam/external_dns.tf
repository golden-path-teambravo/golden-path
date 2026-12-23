# ExternalDNS (TEAMBRAVO-85)
#
# Created only once the project hosted zone exists (external_dns_zone). The
# permissions are the Route 53 calls ExternalDNS v0.24.0 makes with
# --provider=aws --zone-id-filter --domain-filter and no zone tag filter
# (provider/aws/aws.go at v0.24.0):
# - ListHostedZones on "*": always called (paginated) and filtered by zone ID
#   in memory. Route 53 has no resource-level permissions for this action; it
#   returns zone IDs and names only, no records.
# - ListResourceRecordSets on the project zone only.
# - ChangeResourceRecordSets on the project zone only, and only for A, AAAA and
#   TXT records (alias records to the NLB and TXT ownership records) whose names
#   are inside the project domain. No wildcard zone ARN anywhere.
#   Both condition keys are multivalued, one value per change in the batch, so
#   ForAllValues makes every change in a batch match: one out-of-scope change
#   denies the whole batch. ForAllValues is also true when a key is missing, so
#   the Null conditions require both keys to be present.
# ListTagsForResources is not granted: ExternalDNS only calls it when a zone
# tag filter is set, and we use the zone ID filter instead.

locals {
  external_dns_enabled = var.external_dns_zone != null
}

data "aws_iam_policy_document" "external_dns_trust" {
  count = local.external_dns_enabled ? 1 : 0

  statement {
    effect = "Allow"

    actions = [
      "sts:AssumeRole",
      "sts:TagSession"
    ]

    principals {
      type        = "Service"
      identifiers = ["pods.eks.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/eks-cluster-name"
      values   = ["${var.project_name}-eks"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/kubernetes-namespace"
      values   = ["external-dns"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/kubernetes-service-account"
      values   = ["external-dns"]
    }
  }
}

resource "aws_iam_role" "external_dns" {
  count = local.external_dns_enabled ? 1 : 0

  name               = "${var.project_name}-external-dns-role"
  assume_role_policy = data.aws_iam_policy_document.external_dns_trust[0].json
  tags               = var.tags
}

data "aws_iam_policy_document" "external_dns" {
  count = local.external_dns_enabled ? 1 : 0

  statement {
    sid       = "ListHostedZones"
    effect    = "Allow"
    actions   = ["route53:ListHostedZones"]
    resources = ["*"]
  }

  statement {
    sid       = "ReadProjectZoneRecords"
    effect    = "Allow"
    actions   = ["route53:ListResourceRecordSets"]
    resources = [var.external_dns_zone.arn]
  }

  statement {
    sid       = "ChangeProjectZoneRecords"
    effect    = "Allow"
    actions   = ["route53:ChangeResourceRecordSets"]
    resources = [var.external_dns_zone.arn]

    condition {
      test     = "ForAllValues:StringEquals"
      variable = "route53:ChangeResourceRecordSetsRecordTypes"
      values   = ["A", "AAAA", "TXT"]
    }

    condition {
      test     = "ForAllValues:StringLike"
      variable = "route53:ChangeResourceRecordSetsNormalizedRecordNames"
      values   = ["*.${var.external_dns_zone.domain}"]
    }

    condition {
      test     = "Null"
      variable = "route53:ChangeResourceRecordSetsRecordTypes"
      values   = ["false"]
    }

    condition {
      test     = "Null"
      variable = "route53:ChangeResourceRecordSetsNormalizedRecordNames"
      values   = ["false"]
    }
  }
}

resource "aws_iam_role_policy" "external_dns" {
  count = local.external_dns_enabled ? 1 : 0

  name   = "${var.project_name}-external-dns"
  role   = aws_iam_role.external_dns[0].id
  policy = data.aws_iam_policy_document.external_dns[0].json
}
