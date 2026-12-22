# SQS monitoring Pod Identity (TEAMBRAVO-96)
resource "aws_eks_pod_identity_association" "sqs_monitoring" {
  cluster_name    = module.eks.cluster_name
  namespace       = "monitoring"
  service_account = "sqs-monitoring"
  role_arn        = data.aws_iam_role.sqs_monitoring.arn

  tags = merge(local.common_tags, {
    service = "sqs-monitoring"
  })
}
