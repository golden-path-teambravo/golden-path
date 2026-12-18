# Worker queue and its dead-letter queue
module "queue" {
  source = "../queue"

  name = var.name
  tags = var.tags
}

# Link the worker service account to its IAM role
resource "aws_eks_pod_identity_association" "this" {
  cluster_name    = var.cluster_name
  namespace       = var.namespace
  service_account = var.service_account
  role_arn        = var.role_arn

  tags = var.tags
}

moved {
  from = aws_sqs_queue.this
  to   = module.queue.aws_sqs_queue.this
}